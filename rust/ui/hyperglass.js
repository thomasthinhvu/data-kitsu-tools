/**
 * Authentic HyperGlass (#hg) parameter model & WebGL2 bezel refraction layer
 * ported from rustyfiles (rf-settings `HG_DEFAULT = [52, 50, 67, 62, 50]`,
 * rf-glass `Look::regular`, rf-app `glass_washes` & `glass_bar_wash`).
 */
(function (global) {
  const HYPERGLASS_DEFAULTS = {
    frost: 52,
    tint: 50,
    refraction: 67,
    saturation: 62,
    surface: 50,
    flatMaximized: false,
    freezeBehind: false,
  };

  function clamp100(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return 0;
    return Math.max(0, Math.min(100, n));
  }

  function piece(val, mid, at0, atMid, at100) {
    const v = clamp100(val);
    if (v <= mid) return mid === 0 ? atMid : at0 + ((atMid - at0) * v) / mid;
    return mid === 100 ? atMid : atMid + ((at100 - atMid) * (v - mid)) / (100 - mid);
  }

  function glassWashes(dark, surface) {
    const [w50, c50] = dark ? [0.18, 0.22] : [0.2, 0.35];
    const [w100, c100] = dark ? [0.4, 0.45] : [0.3, 0.5];
    const v = clamp100(surface);
    if (v <= 50) {
      const t = v / 50;
      return [w50 * t, c50 * t];
    }
    const t = (v - 50) / 50;
    return [w50 + (w100 - w50) * t, c50 + (c100 - c50) * t];
  }

  function glassBarWash(surface) {
    return 0.4 + 0.3 * (clamp100(surface) / 100);
  }

  function computeHyperGlassLook(params, theme = "dark") {
    const p = { ...HYPERGLASS_DEFAULTS, ...(params || {}) };
    const dark = theme !== "light";
    const tintAlpha = dark
      ? piece(p.tint, HYPERGLASS_DEFAULTS.tint, 0.0, 0.1, 0.2)
      : piece(p.tint, HYPERGLASS_DEFAULTS.tint, 0.0, 0.7, 0.92);
    const lum = dark ? piece(p.tint, HYPERGLASS_DEFAULTS.tint, 1.0, 0.8, 0.6) : 1.0;
    const refraction = p.flatMaximized
      ? 0
      : piece(p.refraction, HYPERGLASS_DEFAULTS.refraction, 0.0, 1.6, 2.4);
    const blur = piece(p.frost, HYPERGLASS_DEFAULTS.frost, 0.0, 10.351, 20.0);
    const saturation = piece(p.saturation, HYPERGLASS_DEFAULTS.saturation, 1.0, 2.252, 3.0);
    const [windowWash, contentWash] = glassWashes(dark, p.surface);
    const barWash = glassBarWash(p.surface);
    return {
      blur,
      tintAlpha,
      lum,
      refraction,
      saturation,
      windowWash,
      contentWash,
      barWash,
      frostEdge: 0.12,
      bendDepth: p.flatMaximized ? 0 : 0.08,
      dispersion: p.flatMaximized ? 0 : 0.45,
      rimShine: p.flatMaximized ? 0.15 : 0.45,
    };
  }

  function computeBackdropLuma(r, g, b) {
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255;
  }

  function resolveHyperGlassTone(luma, previous, hysteresis = 0.08) {
    if (previous === "dark" && luma > 0.5 + hysteresis) return "light";
    if (previous === "light" && luma < 0.5 - hysteresis) return "dark";
    return previous;
  }

  function shouldThrottleHyperGlass({ visible, focused, freezeBehind }) {
    if (!visible) return true;
    if (freezeBehind && !focused) return true;
    return false;
  }

  function stepEdgeSpring(edge, target, stiffness, damping, dt) {
    const force = (target - edge.x) * stiffness - edge.v * damping;
    edge.v += force * dt;
    edge.x += edge.v * dt;
    const settled = Math.abs(target - edge.x) < 0.001 && Math.abs(edge.v) < 0.01;
    if (settled) {
      edge.x = target;
      edge.v = 0;
    }
    return !settled;
  }

  function readParamsFromSession(session) {
    const s = session || {};
    return {
      frost: s.hg_frost ?? HYPERGLASS_DEFAULTS.frost,
      tint: s.hg_tint ?? HYPERGLASS_DEFAULTS.tint,
      refraction: s.hg_refraction ?? HYPERGLASS_DEFAULTS.refraction,
      saturation: s.hg_saturation ?? HYPERGLASS_DEFAULTS.saturation,
      surface: s.hg_surface ?? HYPERGLASS_DEFAULTS.surface,
      flatMaximized: !!s.hg_flat_maximized,
      freezeBehind: !!s.hg_freeze_behind,
    };
  }

  // Lightweight WebGL2 bezel refraction ambient canvas for #hg mode
  const bezelState = {
    gl: null,
    prog: null,
    raf: 0,
    active: false,
    canvas: null,
    uniforms: {},
    params: { ...HYPERGLASS_DEFAULTS },
    startTs: performance.now(),
  };

  function initBezelGL(canvas) {
    if (bezelState.gl) return true;
    const gl = canvas.getContext("webgl2", { antialias: true, alpha: false, powerPreference: "low-power" });
    if (!gl) return false;
    const vsSrc = `#version 300 es
      in vec2 aPos;
      out vec2 vUv;
      void main() {
        vUv = aPos * 0.5 + 0.5;
        gl_Position = vec4(aPos, 0.0, 1.0);
      }`;
    const fsSrc = `#version 300 es
      precision mediump float;
      in vec2 vUv;
      out vec4 fragColor;
      uniform float uTime;
      uniform float uRefract;
      uniform float uSat;
      uniform float uLum;
      uniform float uTint;
      uniform vec2 uRes;

      vec3 backdrop(vec2 uv, float t) {
        float wave1 = sin(uv.x * 3.1 + t * 0.18) * cos(uv.y * 2.7 - t * 0.12);
        float wave2 = sin((uv.x - uv.y) * 4.0 + t * 0.14);
        vec3 base = vec3(0.055, 0.068, 0.11);
        vec3 teal = vec3(0.06, 0.34, 0.38) * smoothstep(0.1, 0.95, 1.0 - distance(uv, vec2(0.18 + 0.06 * sin(t * 0.11), 0.24)));
        vec3 amber = vec3(0.42, 0.24, 0.05) * smoothstep(0.1, 0.95, 1.0 - distance(uv, vec2(0.82, 0.78 + 0.05 * cos(t * 0.09))));
        vec3 violet = vec3(0.20, 0.12, 0.34) * smoothstep(0.15, 0.95, 1.0 - distance(uv, vec2(0.55 + 0.08 * wave2, 0.35 + 0.05 * wave1)));
        return base + teal * 0.65 + amber * 0.45 + violet * 0.55;
      }

      void main() {
        vec2 uv = vUv;
        float t = uTime;
        // Bezel refraction edge distance
        vec2 edge = min(uv, 1.0 - uv);
        float minEdge = min(edge.x * (uRes.x / max(uRes.y, 1.0)), edge.y);
        float bezel = 1.0 - smoothstep(0.0, 0.12, minEdge);
        vec2 dir = normalize(uv - 0.5 + 0.0001);
        float bend = bezel * uRefract * 0.012;
        vec3 col;
        col.r = backdrop(uv + dir * bend * 1.15, t).r;
        col.g = backdrop(uv + dir * bend, t).g;
        col.b = backdrop(uv + dir * bend * 0.85, t).b;

        float luma = dot(col, vec3(0.2126, 0.7152, 0.0722));
        col = mix(vec3(luma), col, uSat);
        col *= uLum;
        col = mix(col, vec3(0.078, 0.078, 0.094), uTint * 0.55);
        // Subtle 1px rim shine on outer bezel
        float rim = (1.0 - smoothstep(0.0, 0.012, minEdge)) * 0.14 * (0.5 + 0.5 * uRefract);
        col += vec3(rim);
        fragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
      }`;

    const compile = (type, src) => {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      return gl.getShaderParameter(sh, gl.COMPILE_STATUS) ? sh : null;
    };
    const vs = compile(gl.VERTEX_SHADER, vsSrc);
    const fs = compile(gl.FRAGMENT_SHADER, fsSrc);
    if (!vs || !fs) return false;
    const prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return false;

    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, "aPos");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

    bezelState.gl = gl;
    bezelState.prog = prog;
    bezelState.uniforms = {
      uTime: gl.getUniformLocation(prog, "uTime"),
      uRefract: gl.getUniformLocation(prog, "uRefract"),
      uSat: gl.getUniformLocation(prog, "uSat"),
      uLum: gl.getUniformLocation(prog, "uLum"),
      uTint: gl.getUniformLocation(prog, "uTint"),
      uRes: gl.getUniformLocation(prog, "uRes"),
    };
    return true;
  }

  function resizeBezel() {
    const c = bezelState.canvas;
    const gl = bezelState.gl;
    if (!c || !gl) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    const w = Math.max(1, Math.floor(window.innerWidth * dpr));
    const h = Math.max(1, Math.floor(window.innerHeight * dpr));
    if (c.width !== w || c.height !== h) {
      c.width = w;
      c.height = h;
      gl.viewport(0, 0, w, h);
    }
  }

  function renderBezelFrame(now) {
    if (!bezelState.active) return;
    const throttled = shouldThrottleHyperGlass({
      visible: document.visibilityState === "visible",
      focused: document.hasFocus(),
      freezeBehind: !!bezelState.params.freezeBehind,
    });
    if (!throttled && bezelState.gl && bezelState.prog) {
      resizeBezel();
      const gl = bezelState.gl;
      const look = computeHyperGlassLook(bezelState.params, "dark");
      gl.useProgram(bezelState.prog);
      gl.uniform1f(bezelState.uniforms.uTime, (now - bezelState.startTs) / 1000);
      gl.uniform1f(bezelState.uniforms.uRefract, look.refraction);
      gl.uniform1f(bezelState.uniforms.uSat, look.saturation);
      gl.uniform1f(bezelState.uniforms.uLum, look.lum);
      gl.uniform1f(bezelState.uniforms.uTint, look.tintAlpha);
      gl.uniform2f(bezelState.uniforms.uRes, bezelState.canvas.width, bezelState.canvas.height);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }
    bezelState.raf = requestAnimationFrame(renderBezelFrame);
  }

  function applyHyperGlassTheme(mode, params) {
    const root = document.documentElement;
    const canvas = document.getElementById("hgBezelCanvas");
    const isHg = mode === "hyperglass";
    const p = { ...HYPERGLASS_DEFAULTS, ...(params || {}) };
    bezelState.params = p;

    if (!isHg) {
      root.removeAttribute("data-ui-theme");
      bezelState.active = false;
      if (bezelState.raf) {
        cancelAnimationFrame(bezelState.raf);
        bezelState.raf = 0;
      }
      if (canvas) canvas.classList.add("hidden");
      return;
    }

    const look = computeHyperGlassLook(p, "dark");
    root.setAttribute("data-ui-theme", "hyperglass");
    root.style.setProperty("--hg-blur", `${look.blur.toFixed(2)}px`);
    root.style.setProperty("--hg-lum", look.lum.toFixed(3));
    root.style.setProperty("--hg-sat", look.saturation.toFixed(3));
    root.style.setProperty("--hg-window-bg", `rgba(20, 20, 24, ${look.windowWash.toFixed(3)})`);
    root.style.setProperty("--hg-card-bg", `rgba(28, 22, 24, ${(look.contentWash * 0.85).toFixed(3)})`);
    root.style.setProperty("--hg-bar-bg", `rgba(28, 22, 24, ${(look.barWash * 0.42).toFixed(3)})`);
    root.style.setProperty("--hg-pill-bg", `rgba(255, 255, 255, ${Math.max(0.08, look.contentWash * 0.65).toFixed(3)})`);
    root.style.setProperty("--hg-tint-bg", `rgba(20, 20, 24, ${look.tintAlpha.toFixed(3)})`);
    root.style.setProperty("--hg-border", `rgba(255, 255, 255, 0.14)`);
    root.style.setProperty("--hg-outline", `rgba(0, 0, 0, 0.22)`);

    if (canvas) {
      canvas.classList.remove("hidden");
      bezelState.canvas = canvas;
      if (initBezelGL(canvas) && !bezelState.active) {
        bezelState.active = true;
        bezelState.raf = requestAnimationFrame(renderBezelFrame);
      }
    }
  }

  global.HyperGlass = {
    DEFAULTS: HYPERGLASS_DEFAULTS,
    computeLook: computeHyperGlassLook,
    glassWashes,
    glassBarWash,
    computeBackdropLuma,
    resolveTone: resolveHyperGlassTone,
    shouldThrottle: shouldThrottleHyperGlass,
    stepEdgeSpring,
    readParamsFromSession,
    apply: applyHyperGlassTheme,
  };
})(window);
