/* Video Copy Analyzer · Precision Motion, Volumetric Aurora & Dual-Theme Engine
 * Zero dependencies, 60fps Canvas 2D rendering, strict zero-idle-DOM-mutation guarantee.
 */
(() => {
  const reducedMotion = () => window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const isLightTheme = () => document.documentElement.dataset.theme === 'light';

  /* 1. Calibrated Vernier Scale Markup (every 5th tick major, edge fade in CSS) */
  function vernierMarkup(ticks = 41, focusIndex = 20) {
    const out = [];
    for (let i = 0; i < ticks; i++) {
      const cls = i === focusIndex ? 'focus' : (i % 5 === 0 ? 'major' : '');
      out.push(`<span${cls ? ` class="${cls}"` : ''}></span>`);
    }
    return `<div class="vca-vernier-bar" aria-hidden="true">${out.join('')}</div>`;
  }

  /* 2. Volumetric Atmospheric Aurora + Interactive Micro-Constellation (Zero Rigid Cursor Drag) */
  let activeFieldCleanup = null;
  function mountSignalField(canvas) {
    if (activeFieldCleanup) { activeFieldCleanup(); activeFieldCleanup = null; }
    if (!canvas || !canvas.getContext) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const host = canvas.parentElement;
    let width = 0, height = 0, dpr = 1, raf = 0, disposed = false;
    let lastTime = performance.now();
    let pointerActive = false;
    let targetPx = 0.78, targetPy = 0.36;
    let smoothPx = 0.78, smoothPy = 0.36;
    let spotStrength = 0;

    // 52 depth-layered organic photon nodes with independent slow drift
    const particles = Array.from({ length: 52 }, (_, i) => {
      const seedA = Math.sin(i * 12.9898) * 43758.5453;
      const seedB = Math.sin(i * 78.233) * 43758.5453;
      const randA = seedA - Math.floor(seedA);
      const randB = seedB - Math.floor(seedB);
      return {
        bx: randA,
        by: randB,
        z: 0.35 + ((i % 7) / 6) * 0.65,
        phase: i * 0.61,
        speed: 0.25 + (i % 5) * 0.08,
        major: i % 6 === 0,
      };
    });

    function resize() {
      if (!host) return;
      const rect = host.getBoundingClientRect();
      width = Math.max(1, Math.round(rect.width));
      height = Math.max(1, Math.round(rect.height));
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (reducedMotion()) draw(0);
    }

    function drawOrb(x, y, radius, innerRgba, midRgba, outerRgba) {
      const grad = ctx.createRadialGradient(x, y, 0, x, y, radius);
      grad.addColorStop(0, innerRgba);
      grad.addColorStop(0.45, midRgba);
      grad.addColorStop(1, outerRgba);
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, Math.PI * 2);
      ctx.fill();
    }

    function draw(now) {
      const t = now * 0.001;
      const dt = Math.min(0.05, Math.max(0.001, (now - lastTime) * 0.001));
      lastTime = now;

      const alpha = reducedMotion() ? 1 : (1 - Math.exp(-6.2 * dt));
      smoothPx += (targetPx - smoothPx) * alpha;
      smoothPy += (targetPy - smoothPy) * alpha;
      const targetStrength = pointerActive ? 1 : 0;
      spotStrength += (targetStrength - spotStrength) * (1 - Math.exp(-4.5 * dt));

      const light = isLightTheme();
      ctx.clearRect(0, 0, width, height);

      // Layer A: Liquid slow-drifting volumetric aurora fields (decoupled from cursor!)
      const minDim = Math.min(width, height);
      const o1x = width * (0.78 + Math.sin(t * 0.19) * 0.08);
      const o1y = height * (0.28 + Math.cos(t * 0.15) * 0.09);
      const o2x = width * (0.24 + Math.cos(t * 0.13) * 0.07);
      const o2y = height * (0.76 + Math.sin(t * 0.17) * 0.07);
      const o3x = width * (0.56 + Math.sin(t * 0.11 + 1.4) * 0.09);
      const o3y = height * (0.52 + Math.cos(t * 0.14 + 0.8) * 0.08);

      if (light) {
        drawOrb(o1x, o1y, minDim * 0.62, 'rgba(59, 130, 246, 0.13)', 'rgba(96, 165, 250, 0.05)', 'rgba(244, 246, 250, 0)');
        drawOrb(o2x, o2y, minDim * 0.56, 'rgba(14, 165, 233, 0.085)', 'rgba(56, 189, 248, 0.03)', 'rgba(244, 246, 250, 0)');
        drawOrb(o3x, o3y, minDim * 0.48, 'rgba(245, 158, 11, 0.055)', 'rgba(251, 191, 36, 0.02)', 'rgba(244, 246, 250, 0)');
      } else {
        drawOrb(o1x, o1y, minDim * 0.66, 'rgba(96, 181, 255, 0.16)', 'rgba(43, 127, 255, 0.065)', 'rgba(5, 6, 8, 0)');
        drawOrb(o2x, o2y, minDim * 0.58, 'rgba(45, 212, 191, 0.07)', 'rgba(56, 189, 248, 0.025)', 'rgba(5, 6, 8, 0)');
        drawOrb(o3x, o3y, minDim * 0.52, 'rgba(99, 102, 241, 0.07)', 'rgba(59, 130, 246, 0.02)', 'rgba(5, 6, 8, 0)');
      }

      // Layer B: Soft cursor silk-sheen halo (whisper subtle, never looks like dragging an object)
      const px = width * smoothPx;
      const py = height * smoothPy;
      if (spotStrength > 0.01) {
        const haloR = Math.max(180, minDim * 0.42);
        const haloAlpha = (light ? 0.075 : 0.085) * spotStrength;
        drawOrb(
          px, py, haloR,
          light ? `rgba(37, 99, 235, ${haloAlpha.toFixed(3)})` : `rgba(125, 200, 255, ${haloAlpha.toFixed(3)})`,
          light ? `rgba(59, 130, 246, ${(haloAlpha * 0.35).toFixed(3)})` : `rgba(59, 130, 246, ${(haloAlpha * 0.32).toFixed(3)})`,
          'rgba(0, 0, 0, 0)'
        );
      }

      // Layer C: Poised architectural instrument ring anchored in top-right (stationary, refined)
      const ax = width * 0.84;
      const ay = height * 0.24;
      const ar = Math.max(54, Math.min(92, minDim * 0.16));
      ctx.save();
      ctx.strokeStyle = light ? 'rgba(15, 23, 42, 0.055)' : 'rgba(255, 255, 255, 0.05)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.arc(ax, ay, ar * 1.48, 0, Math.PI * 2);
      ctx.stroke();

      ctx.strokeStyle = light ? 'rgba(37, 99, 235, 0.16)' : 'rgba(96, 181, 255, 0.16)';
      ctx.beginPath();
      ctx.arc(ax, ay, ar, 0, Math.PI * 2);
      ctx.stroke();

      const arcStart = t * 0.24;
      ctx.strokeStyle = light ? 'rgba(37, 99, 235, 0.55)' : 'rgba(96, 181, 255, 0.62)';
      ctx.lineWidth = 1.4;
      ctx.beginPath();
      ctx.arc(ax, ay, ar, arcStart, arcStart + 0.85);
      ctx.stroke();
      ctx.restore();

      // Layer D: Floating constellation particles with local magnetic ripple near cursor
      const rippleRadius = 175;
      for (let i = 0; i < particles.length; i++) {
        const p = particles[i];
        let x = p.bx * width + Math.sin(t * p.speed + p.phase) * 14 * p.z;
        let y = p.by * height + Math.cos(t * (p.speed * 0.85) + p.phase * 1.3) * 11 * p.z;

        let boost = 0;
        if (spotStrength > 0.02) {
          const dx = x - px;
          const dy = y - py;
          const dist = Math.hypot(dx, dy);
          if (dist > 1 && dist < rippleRadius) {
            const influence = (1 - dist / rippleRadius) * spotStrength;
            const push = influence * influence * 14 * p.z;
            x += (dx / dist) * push;
            y += (dy / dist) * push;
            boost = influence;
          }
        }

        const breath = 0.5 + 0.5 * Math.sin(t * 0.9 + p.phase);
        const baseAlpha = (p.major ? 0.34 : 0.16) * (0.65 + 0.35 * breath) * p.z;
        const finalAlpha = Math.min(0.88, baseAlpha + boost * 0.45);
        const radius = (p.major ? 1.8 : 1.15) * (0.75 + 0.25 * p.z) + boost * 0.85;

        if (light) {
          ctx.fillStyle = boost > 0.2 || p.major
            ? `rgba(37, 99, 235, ${finalAlpha.toFixed(3)})`
            : `rgba(71, 85, 105, ${(finalAlpha * 0.72).toFixed(3)})`;
        } else {
          ctx.fillStyle = boost > 0.2 || p.major
            ? `rgba(116, 192, 255, ${finalAlpha.toFixed(3)})`
            : `rgba(216, 230, 250, ${finalAlpha.toFixed(3)})`;
        }
        ctx.beginPath();
        ctx.arc(x, y, radius, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    function loop(now) {
      if (disposed || !canvas.isConnected) { cleanup(); return; }
      if (!document.hidden) draw(now);
      raf = requestAnimationFrame(loop);
    }

    const onMove = e => {
      if (!host) return;
      const r = host.getBoundingClientRect();
      if (!r.width || !r.height) return;
      pointerActive = true;
      targetPx = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width));
      targetPy = Math.max(0, Math.min(1, (e.clientY - r.top) / r.height));
    };
    const onLeave = () => { pointerActive = false; };

    const ro = new ResizeObserver(resize);
    if (host) {
      ro.observe(host);
      host.addEventListener('pointermove', onMove, { passive: true });
      host.addEventListener('pointerleave', onLeave, { passive: true });
    }
    resize();

    if (reducedMotion()) {
      draw(0);
    } else {
      raf = requestAnimationFrame(loop);
    }

    function cleanup() {
      disposed = true;
      cancelAnimationFrame(raf);
      ro.disconnect();
      if (host) {
        host.removeEventListener('pointermove', onMove);
        host.removeEventListener('pointerleave', onLeave);
      }
    }
    activeFieldCleanup = cleanup;
  }

  /* 3. Tabular Counter Reveal (GPU CSS animation, zero DOM mutations for MutationObserver cleanliness) */
  function animateCounters() {}

  /* 4. Optical Specular Cursor Sheen on Launch Cards */
  function bindCardSheen(root) {
    if (!root || reducedMotion()) return;
    root.querySelectorAll('.vca-launch-card').forEach(card => {
      card.addEventListener('pointermove', e => {
        const r = card.getBoundingClientRect();
        card.style.setProperty('--mx', `${(e.clientX - r.left).toFixed(1)}px`);
        card.style.setProperty('--my', `${(e.clientY - r.top).toFixed(1)}px`);
      }, { passive: true });
    });
  }

  /* 5. Spring-Gliding Sidebar Navigation Indicator */
  function syncNavGlide() {
    const navEl = document.querySelector('aside nav');
    if (!navEl) return;
    let indicator = navEl.querySelector('.nav-glide-indicator');
    if (!indicator) {
      indicator = document.createElement('div');
      indicator.className = 'nav-glide-indicator';
      indicator.setAttribute('aria-hidden', 'true');
      navEl.prepend(indicator);
      navEl.classList.add('has-glide');
    }
    const active = navEl.querySelector('button.active');
    if (!active) {
      indicator.style.opacity = '0';
      return;
    }
    indicator.style.opacity = '1';
    indicator.style.height = `${active.offsetHeight}px`;
    indicator.style.transform = `translateY(${active.offsetTop}px)`;
  }

  /* 6. Dual-Theme Manager (Obsidian Night / Ceramic Daylight) */
  const THEME_STORAGE = 'vca-theme';
  function getTheme() {
    return document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
  }
  function updateThemeControls() {
    const light = isLightTheme();
    document.querySelectorAll('[data-theme-toggle]').forEach(btn => {
      btn.setAttribute('aria-pressed', String(light));
      const label = btn.querySelector('.theme-label');
      if (label) label.textContent = light ? '切换夜间模式' : '切换日间模式';
      const sun = btn.querySelector('.icon-sun');
      const moon = btn.querySelector('.icon-moon');
      if (sun) sun.classList.toggle('hidden', light);
      if (moon) moon.classList.toggle('hidden', !light);
    });
    const collectorPage = document.getElementById('collectorPage');
    if (collectorPage) {
      collectorPage.dataset.theme = light ? 'light' : 'dark';
      const shadowHost = collectorPage.shadowRoot?.host;
      if (shadowHost) shadowHost.setAttribute('data-theme', light ? 'light' : 'dark');
    }
  }
  function setTheme(theme) {
    const next = theme === 'light' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem(THEME_STORAGE, next); } catch {}
    try { window.pywebview?.api?.set_theme?.(next); } catch {}
    updateThemeControls();
  }
  function toggleTheme() {
    setTheme(getTheme() === 'light' ? 'dark' : 'light');
  }

  document.addEventListener('click', e => {
    if (e.target.closest('[data-theme-toggle]')) toggleTheme();
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', updateThemeControls, { once: true });
  } else {
    updateThemeControls();
  }

  /* 7. Global '/' shortcut to focus works search */
  document.addEventListener('keydown', e => {
    if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (document.activeElement?.tagName || '').toLowerCase();
    if (['input', 'textarea', 'select'].includes(tag) || document.activeElement?.isContentEditable) return;
    const search = document.getElementById('scopeQuery') || document.getElementById('contentQuery');
    if (search && search.offsetParent !== null) {
      e.preventDefault();
      search.focus();
      search.select?.();
    }
  });

  window.addEventListener('resize', () => requestAnimationFrame(syncNavGlide), { passive: true });

  window.VCAMotion = {
    vernierMarkup,
    mountSignalField,
    animateCounters,
    bindCardSheen,
    syncNavGlide,
    getTheme,
    setTheme,
    toggleTheme,
    updateThemeControls,
  };
})();
