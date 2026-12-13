/* Thomas Sprock design system, the live scene without React (window.TSprockScene). Load three.js r158 first. MIT License, (c) 2026 Thomas Sprock. */
(() => {
  // ../ds/project/components/src/scene.js
  function rgbOf(css) {
    try {
      const c = document.createElement("canvas");
      c.width = c.height = 1;
      const x = c.getContext("2d");
      x.fillStyle = "#8fc1ff";
      x.fillStyle = css;
      x.fillRect(0, 0, 1, 1);
      const d = x.getImageData(0, 0, 1, 1).data;
      return [d[0] / 255, d[1] / 255, d[2] / 255];
    } catch (e) {
      return [0.56, 0.76, 1];
    }
  }
  var gauss = () => (Math.random() + Math.random() + Math.random() - 1.5) / 1.5;
  var DUST_VS = "uniform float uPx; attribute float aS; varying float vA; void main(){ vec4 mv=modelViewMatrix*vec4(position,1.); vA=clamp(aS*.55,.5,1.); gl_PointSize=max(aS*uPx*10./(-mv.z),1.); gl_Position=projectionMatrix*mv; }";
  var DUST_FS = "uniform vec3 uC; varying float vA; void main(){ float d=length(gl_PointCoord-.5); float a=smoothstep(.5,.05,d); gl_FragColor=vec4(uC*a*vA,a*vA); }";
  function dustCloud(T, n, place, px) {
    const pos = new Float32Array(n * 3), sz = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      place(i, pos);
      sz[i] = Math.random() < 0.035 ? 2.4 + Math.random() * 1.4 : 0.75 + Math.random();
    }
    const geo = new T.BufferGeometry();
    geo.setAttribute("position", new T.BufferAttribute(pos, 3));
    geo.setAttribute("aS", new T.BufferAttribute(sz, 1));
    const mat = new T.ShaderMaterial({ transparent: true, depthWrite: false, blending: T.AdditiveBlending, vertexShader: DUST_VS, fragmentShader: DUST_FS, uniforms: { uPx: { value: px }, uC: { value: new T.Color() } } });
    return new T.Points(geo, mat);
  }
  var shell = (r0, r1) => (i, pos) => {
    const u = Math.random() * 2 - 1, p = Math.random() * Math.PI * 2, rr = r0 + Math.random() * (r1 - r0), s = Math.sqrt(1 - u * u);
    pos[i * 3] = s * Math.cos(p) * rr;
    pos[i * 3 + 1] = u * rr;
    pos[i * 3 + 2] = s * Math.sin(p) * rr;
  };
  var CORE_VS = [
    "uniform float uT; varying vec3 vN; varying vec3 vV;",
    "float d(vec3 n){ return .17*sin(2.6*n.x+uT*.5)*sin(2.1*n.y-uT*.37)+.11*sin(3.1*n.z+1.7*n.x-uT*.44)+.06*sin(4.3*n.y+2.2*n.z+uT*.3); }",
    "vec3 P(vec3 n){ return n*(1.32+d(n)); }",
    "void main(){ vec3 n=normalize(position);",
    " vec3 t=normalize(cross(n,abs(n.y)<.99?vec3(0.,1.,0.):vec3(1.,0.,0.))); vec3 b=cross(n,t); float e=.03;",
    " vec3 p0=P(n), p1=P(normalize(n+t*e)), p2=P(normalize(n+b*e));",
    " vec4 mv=modelViewMatrix*vec4(p0,1.); vN=normalize(normalMatrix*normalize(cross(p1-p0,p2-p0))); vV=normalize(-mv.xyz);",
    " gl_Position=projectionMatrix*mv; }"
  ].join("\n");
  var CORE_FS = [
    "uniform vec3 uTint; uniform vec3 uRim; varying vec3 vN; varying vec3 vV;",
    "void main(){ vec3 n=normalize(vN), v=normalize(vV); float f=pow(1.-max(dot(n,v),0.),2.4);",
    " vec3 rf=reflect(-v,n);",
    " float h1=pow(max(dot(rf,normalize(vec3(.45,.75,.5))),0.),70.);",
    " float h2=pow(max(dot(rf,normalize(vec3(-.7,.25,.65))),0.),18.)*.35;",
    " float band=smoothstep(.35,.95,sin(rf.y*4.+rf.x*2.5)*.5+.5)*.45+smoothstep(.8,1.,sin(rf.x*7.-rf.z*3.)*.5+.5)*.5;",
    " vec3 col=uTint*(.2+band)+uRim*f*.95+vec3(1.)*(h1*1.5+h2);",
    " gl_FragColor=vec4(col,clamp(.5+f*.65+h1+h2,0.,1.)); }"
  ].join("\n");
  function buildCore(T, g, pr, light) {
    const coreMat = new T.ShaderMaterial({ transparent: true, vertexShader: CORE_VS, fragmentShader: CORE_FS, uniforms: { uT: { value: 0 }, uTint: { value: new T.Color() }, uRim: { value: new T.Color() } } });
    const core = new T.Mesh(new T.IcosahedronGeometry(1, 40), coreMat);
    core.renderOrder = 2;
    g.add(core);
    const rings = [[2.35, 1.25, 0.35, 0.55, 0.1], [2.9, 0.5, -0.9, 0.32, -0.07], [3.7, 1.42, 0.18, 0.2, 0.04]].map((d) => {
      const pts = [];
      for (let i = 0; i < 256; i++) {
        const a = i / 256 * Math.PI * 2;
        pts.push(new T.Vector3(Math.cos(a) * d[0], 0, Math.sin(a) * d[0]));
      }
      const l = new T.LineLoop(new T.BufferGeometry().setFromPoints(pts), new T.LineBasicMaterial({ color: 13885166, transparent: true, opacity: d[3] }));
      l.rotation.set(d[1], 0, d[2]);
      l.userData.v = d[4];
      g.add(l);
      return l;
    });
    const N = light ? 3e3 : 7600, disc = Math.round(N * 0.88), halo = shell(2.4, 5.8);
    const dust = dustCloud(T, N, (i, pos) => {
      if (i >= disc) return halo(i, pos);
      const rad = 1.9 + Math.pow(Math.random(), 1.5) * 3.6, a = Math.random() * Math.PI * 2;
      pos[i * 3] = Math.cos(a) * rad;
      pos[i * 3 + 1] = gauss() * (0.06 + rad * 0.035);
      pos[i * 3 + 2] = Math.sin(a) * rad;
    }, pr * 1.45);
    dust.rotation.set(0.32, 0, 0.28);
    g.add(dust);
    return {
      update(t) {
        coreMat.uniforms.uT.value = t;
        core.rotation.y = t * 0.12;
        dust.rotation.y = t * 0.035;
        rings.forEach((l) => {
          l.rotation.y = t * l.userData.v;
        });
      },
      tint(col, white, navy) {
        coreMat.uniforms.uRim.value.copy(col).lerp(white, 0.42);
        coreMat.uniforms.uTint.value.copy(col).lerp(navy, 0.72);
        dust.material.uniforms.uC.value.copy(col).lerp(white, 0.7);
      },
      scale(k) {
        dust.material.uniforms.uPx.value = pr * 1.45 * k;
      },
      dispose() {
        core.geometry.dispose();
        coreMat.dispose();
        dust.geometry.dispose();
        dust.material.dispose();
        rings.forEach((l) => {
          l.geometry.dispose();
          l.material.dispose();
        });
      }
    };
  }
  var STAR_VS = "varying vec3 vN; varying vec3 vV; void main(){ vec4 mv=modelViewMatrix*vec4(position,1.); vN=normalize(normalMatrix*normal); vV=normalize(-mv.xyz); gl_Position=projectionMatrix*mv; }";
  var STAR_FS = "uniform vec3 uC; uniform float uP; varying vec3 vN; varying vec3 vV; void main(){ float f=max(dot(normalize(vN),normalize(vV)),0.); vec3 col=mix(uC,vec3(1.),.12+.62*f*f)*(.92+.5*uP); gl_FragColor=vec4(col,1.); }";
  var BEAM_VS = "varying vec3 vN; varying vec3 vV; varying float vT; void main(){ vec4 mv=modelViewMatrix*vec4(position,1.); vN=normalize(normalMatrix*normal); vV=normalize(-mv.xyz); vT=uv.y; gl_Position=projectionMatrix*mv; }";
  var BEAM_FS = "uniform vec3 uC; uniform float uP; varying vec3 vN; varying vec3 vV; varying float vT; void main(){ float through=pow(abs(dot(normalize(vN),normalize(vV))),1.6); float along=pow(1.-vT,1.7); gl_FragColor=vec4(uC,through*along*(.34+.5*uP)); }";
  var JET_VS = [
    "uniform float uT,uPx; attribute float aT,aA,aR,aSide,aS; varying float vA;",
    "void main(){ float t=fract(aT+uT*.16); float y=.5+t*4.1; float rad=(.05+.5*t)*aR;",
    " vec4 mv=modelViewMatrix*vec4(cos(aA)*rad,aSide*y,sin(aA)*rad,1.); vA=(1.-t)*(1.-t);",
    " gl_PointSize=max(aS*uPx*10./(-mv.z),1.); gl_Position=projectionMatrix*mv; }"
  ].join("\n");
  var JET_FS = "uniform vec3 uC; varying float vA; void main(){ float d=length(gl_PointCoord-.5); float a=smoothstep(.5,.05,d)*vA; gl_FragColor=vec4(uC*a,a); }";
  function buildPulsar(T, g, pr, light) {
    const made = [];
    const keep = (o) => {
      made.push(o);
      return o;
    };
    const frame = new T.Group();
    frame.rotation.set(0.44, 0, -0.16);
    g.add(frame);
    const spin = new T.Group();
    frame.add(spin);
    const mag = new T.Group();
    mag.rotation.z = 35 * Math.PI / 180;
    spin.add(mag);
    const starMat = keep(new T.ShaderMaterial({ vertexShader: STAR_VS, fragmentShader: STAR_FS, uniforms: { uC: { value: new T.Color() }, uP: { value: 0 } } }));
    mag.add(new T.Mesh(keep(new T.SphereGeometry(0.42, 40, 28)), starMat));
    const cv = document.createElement("canvas");
    cv.width = cv.height = 128;
    const cx2 = cv.getContext("2d"), gr = cx2.createRadialGradient(64, 64, 0, 64, 64, 64);
    gr.addColorStop(0, "rgba(255,255,255,.9)");
    gr.addColorStop(0.25, "rgba(255,255,255,.3)");
    gr.addColorStop(0.6, "rgba(255,255,255,.06)");
    gr.addColorStop(1, "rgba(255,255,255,0)");
    cx2.fillStyle = gr;
    cx2.fillRect(0, 0, 128, 128);
    const glowMat = keep(new T.SpriteMaterial({ map: keep(new T.CanvasTexture(cv)), blending: T.AdditiveBlending, transparent: true, depthWrite: false, depthTest: false }));
    const glow = new T.Sprite(glowMat);
    g.add(glow);
    const lineMats = [0.5, 0.34, 0.2].map((op) => keep(new T.LineBasicMaterial({ transparent: true, opacity: op })));
    [1.45, 2.3, 3.3].forEach((L, li) => {
      for (let k = 0; k < 8; k++) {
        const phi = k / 8 * Math.PI * 2 + li * 0.2, pts = [];
        for (let i = 0; i <= 72; i++) {
          const th = i / 72 * Math.PI, r = L * Math.sin(th) * Math.sin(th), rho = r * Math.sin(th);
          pts.push(new T.Vector3(rho * Math.cos(phi), r * Math.cos(th), rho * Math.sin(phi)));
        }
        mag.add(new T.Line(keep(new T.BufferGeometry().setFromPoints(pts)), lineMats[li]));
      }
    });
    const beamGeo = keep(new T.CylinderGeometry(0.58, 0.06, 4.2, 40, 1, true));
    beamGeo.translate(0, 2.6, 0);
    const beams = [1, -1].map((side) => {
      const m = keep(new T.ShaderMaterial({ transparent: true, depthWrite: false, side: T.DoubleSide, blending: T.AdditiveBlending, vertexShader: BEAM_VS, fragmentShader: BEAM_FS, uniforms: { uC: { value: new T.Color() }, uP: { value: 0 } } }));
      const b = new T.Mesh(beamGeo, m);
      if (side < 0) b.rotation.z = Math.PI;
      mag.add(b);
      return m;
    });
    const N = light ? 700 : 1800, jet = keep(new T.BufferGeometry());
    const P = new Float32Array(N * 3), aT = new Float32Array(N), aA = new Float32Array(N), aR = new Float32Array(N), aSide = new Float32Array(N), aS = new Float32Array(N);
    for (let i = 0; i < N; i++) {
      aT[i] = Math.random();
      aA[i] = Math.random() * Math.PI * 2;
      aR[i] = Math.sqrt(Math.random());
      aSide[i] = i % 2 ? 1 : -1;
      aS[i] = 0.6 + Math.random() * 1.1;
    }
    jet.setAttribute("position", new T.BufferAttribute(P, 3));
    jet.setAttribute("aT", new T.BufferAttribute(aT, 1));
    jet.setAttribute("aA", new T.BufferAttribute(aA, 1));
    jet.setAttribute("aR", new T.BufferAttribute(aR, 1));
    jet.setAttribute("aSide", new T.BufferAttribute(aSide, 1));
    jet.setAttribute("aS", new T.BufferAttribute(aS, 1));
    const jetMat = keep(new T.ShaderMaterial({ transparent: true, depthWrite: false, blending: T.AdditiveBlending, vertexShader: JET_VS, fragmentShader: JET_FS, uniforms: { uT: { value: 0 }, uPx: { value: pr * 1.3 }, uC: { value: new T.Color() } } }));
    const jets = new T.Points(jet, jetMat);
    jets.frustumCulled = false;
    mag.add(jets);
    const halo = dustCloud(T, light ? 900 : 2200, shell(2.2, 6.4), pr * 1.3);
    g.add(halo);
    const axis = new T.Vector3(), eye = new T.Vector3(), q = new T.Quaternion();
    return {
      update(t, cam) {
        spin.rotation.y = t * 0.15625;
        halo.rotation.y = t * 0.02;
        jetMat.uniforms.uT.value = t;
        mag.getWorldQuaternion(q);
        axis.set(0, 1, 0).applyQuaternion(q);
        mag.getWorldPosition(eye);
        eye.subVectors(cam.position, eye).normalize();
        const d = axis.dot(eye), up = Math.pow(Math.max(0, (d - 0.5) / 0.5), 2), dn = Math.pow(Math.max(0, (-d - 0.5) / 0.5), 2), p = Math.max(up, dn);
        beams[0].uniforms.uP.value = up;
        beams[1].uniforms.uP.value = dn;
        starMat.uniforms.uP.value = p;
        const s = 2.3 + p * 2.6;
        glow.scale.set(s, s, 1);
        glowMat.opacity = 0.5 + p * 0.5;
      },
      tint(col, white) {
        starMat.uniforms.uC.value.copy(col).lerp(white, 0.3);
        glowMat.color.copy(col).lerp(white, 0.35);
        lineMats.forEach((m) => m.color.copy(col).lerp(white, 0.45));
        beams.forEach((m) => m.uniforms.uC.value.copy(col).lerp(white, 0.3));
        jetMat.uniforms.uC.value.copy(col).lerp(white, 0.55);
        halo.material.uniforms.uC.value.copy(col).lerp(white, 0.75);
      },
      scale(k) {
        jetMat.uniforms.uPx.value = pr * 1.3 * k;
        halo.material.uniforms.uPx.value = pr * 1.3 * k;
      },
      dispose() {
        made.forEach((o) => o.dispose());
        halo.geometry.dispose();
        halo.material.dispose();
      }
    };
  }
  function startScene(el, canvas, opts) {
    const T = window.THREE, o = opts || {};
    if (!T || !el || !canvas) return null;
    let r;
    try {
      r = new T.WebGLRenderer({ canvas, antialias: true, alpha: true });
    } catch (e) {
      return null;
    }
    const pr = Math.min(window.devicePixelRatio || 1, 1.5);
    r.setPixelRatio(pr);
    const scene = new T.Scene(), cam = new T.PerspectiveCamera(30, 1, 0.1, 100);
    cam.position.set(0, 0, 10);
    const g = new T.Group();
    scene.add(g);
    const impl = (o.variant === "core" ? buildCore : buildPulsar)(T, g, pr, o.density === "light");
    const white = new T.Color("#ffffff"), navy = new T.Color("#0a1120");
    const still = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const state = { raf: 0, seen: true, paused: !!o.paused, focus: typeof o.focus === "number" ? o.focus : 0.5, t0: performance.now(), dead: false };
    const draw = () => {
      g.updateMatrixWorld(true);
      impl.update((performance.now() - state.t0) / 1e3, cam);
      r.render(scene, cam);
    };
    const loop = () => {
      state.raf = 0;
      if (state.dead) return;
      draw();
      if (!still && state.seen && !state.paused && !document.hidden) state.raf = requestAnimationFrame(loop);
    };
    const kick = () => {
      if (!state.raf && !state.dead) state.raf = requestAnimationFrame(loop);
    };
    const retint2 = () => {
      const c = rgbOf(getComputedStyle(el).getPropertyValue("--accent").trim() || "#8fc1ff");
      impl.tint(new T.Color(c[0], c[1], c[2]), white, navy);
      kick();
    };
    const fit = () => {
      const w = el.clientWidth || 1, h = el.clientHeight || 1;
      r.setSize(w, h, false);
      cam.aspect = w / h;
      cam.updateProjectionMatrix();
      g.position.x = (state.focus - 0.5) * 2 * 10 * Math.tan(15 * Math.PI / 180) * (w / h);
      impl.scale(Math.max(0.6, Math.min(1.4, h / 440)));
      kick();
    };
    retint2();
    fit();
    const ro = window.ResizeObserver ? new ResizeObserver(fit) : null;
    if (ro) ro.observe(el);
    const io = window.IntersectionObserver ? new IntersectionObserver((e) => {
      state.seen = e[0].isIntersecting;
      if (state.seen) kick();
    }) : null;
    if (io) io.observe(el);
    const vis = () => kick();
    document.addEventListener("visibilitychange", vis);
    return {
      set(next) {
        if (next && typeof next.focus === "number") state.focus = next.focus;
        if (next && "paused" in next) state.paused = !!next.paused;
        fit();
      },
      retint: retint2,
      destroy(loseContext) {
        state.dead = true;
        cancelAnimationFrame(state.raf);
        if (ro) ro.disconnect();
        if (io) io.disconnect();
        document.removeEventListener("visibilitychange", vis);
        impl.dispose();
        r.dispose();
        if (loseContext && r.forceContextLoss) r.forceContextLoss();
      }
    };
  }

  // ../ds/project/components/src/standalone-scene.js
  var live = /* @__PURE__ */ new Map();
  var watch = null;
  var read = (el) => {
    const f = parseFloat(el.getAttribute("data-focus"));
    return {
      variant: el.getAttribute("data-scene") === "core" ? "core" : "pulsar",
      density: el.getAttribute("data-density") === "light" ? "light" : "full",
      focus: f >= 0 && f <= 1 ? f : 0.5,
      paused: el.hasAttribute("data-paused")
    };
  };
  function retint() {
    live.forEach((x) => x.ctl.retint());
  }
  function unmount(el) {
    const x = live.get(el);
    if (!x) return;
    x.own.disconnect();
    x.ctl.destroy(true);
    x.canvas.remove();
    el.removeAttribute("data-scene-live");
    live.delete(el);
    if (!live.size && watch) {
      watch.disconnect();
      watch = null;
    }
  }
  function mount(el) {
    if (!el || !el.classList || !el.classList.contains("ts-scene")) return false;
    if (live.has(el)) return true;
    if (el.getAttribute("data-theme") !== "dark") el.setAttribute("data-theme", "dark");
    if (!el.hasAttribute("aria-hidden")) el.setAttribute("aria-hidden", "true");
    const opts = read(el), canvas = document.createElement("canvas");
    el.insertBefore(canvas, el.firstChild);
    const ctl = startScene(el, canvas, opts);
    if (!ctl) {
      canvas.remove();
      return false;
    }
    el.setAttribute("data-scene-live", "");
    const own = new MutationObserver(() => {
      const next = read(el);
      if (next.variant !== opts.variant || next.density !== opts.density) {
        unmount(el);
        mount(el);
      } else ctl.set(next);
    });
    own.observe(el, { attributes: true, attributeFilter: ["data-scene", "data-focus", "data-density", "data-paused"] });
    live.set(el, { ctl, canvas, own });
    if (!watch) {
      watch = new MutationObserver(retint);
      watch.observe(document.documentElement, { attributes: true, subtree: true, attributeFilter: ["data-tint", "data-theme"] });
    }
    return true;
  }
  function mountAll(root) {
    let n = 0;
    (root || document).querySelectorAll(".ts-scene[data-scene]").forEach((el) => {
      if (mount(el)) n++;
    });
    return n;
  }
  window.TSprockScene = { version: "1.0", mount, unmount, mountAll, retint };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", () => mountAll());
  else mountAll();
})();
