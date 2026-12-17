// La constelación: 46 puntos que viven entre dos posiciones, "nube" (deriva
// suelta) y "anillo". El estado decide cuánto se acercan al anillo. Las medidas
// están en px a escala de referencia (panel de 640 de ancho) y se multiplican por u.

export const POINT_COUNT = 46;
export const REF_SIZE = 640;
export const BEAT_MS = 1100;
// Ventanas del impulso de corte: cuánto vale un corte y cuánto tarda en poder repetirse.
export const CUT_FRESH_MS = 500;
export const CUT_COOLDOWN_MS = 300;

const TAU = Math.PI * 2;
const CLOUD_RADIUS = 250;
const RING_RADIUS = 150;
const THREAD_REACH = 80;
const DOT_SIZE = 44;
const EASE_MS = 220;

const PARAMS = {
  idle: { focus: 0, spin: 0.0003, dim: 1, drift: 1 },
  listening: { focus: 0.55, spin: 0.0003, dim: 1, drift: 1 },
  thinking: { focus: 0.85, spin: 0.0035, dim: 1, drift: 1 },
  ready: { focus: 1, spin: 0.0005, dim: 1, drift: 1 },
  speaking: { focus: 1, spin: 0.0004, dim: 1, drift: 1 },
  offline: { focus: 0, spin: 0.0001, dim: 0.3, drift: 0.12 },
};

export function stateParams(state) {
  return Object.hasOwn(PARAMS, state) ? PARAMS[state] : PARAMS.idle;
}

export function hexToRgb(hex) {
  const n = parseInt(hex.slice(1), 16);
  return `${(n >> 16) & 255},${(n >> 8) & 255},${n & 255}`;
}

// Latido de "tiene algo": golpe seco y caída exponencial.
export function beatPulse(now) {
  return Math.exp(-((now % BEAT_MS) / BEAT_MS) * 5);
}

// El impulso del corte solo sale si el corte es reciente y no hubo otro impulso
// hace nada: un servidor que reenvíe "cut" por fiabilidad no puede mandar los
// puntos fuera de pantalla.
export function shouldKick(now, cutAt, lastKickAt) {
  return now - cutAt < CUT_FRESH_MS && now - lastKickAt >= CUT_COOLDOWN_MS;
}

export function unitScale(width, height) {
  return Math.min(width, height * 0.6) / REF_SIZE;
}

// El halo se dibuja una sola vez por color y después se estampa con drawImage:
// shadowBlur por frame es lo más caro en el navegador de OBS.
function makeSprite(color, glow) {
  const size = 64;
  const half = size / 2;
  const sprite = document.createElement("canvas");
  sprite.width = size;
  sprite.height = size;
  const g = sprite.getContext("2d");
  if (glow) {
    const rgb = hexToRgb(color);
    const halo = g.createRadialGradient(half, half, 0, half, half, half);
    halo.addColorStop(0, `rgba(${rgb},1)`);
    halo.addColorStop(0.2, `rgba(${rgb},0.9)`);
    halo.addColorStop(0.45, `rgba(${rgb},0.22)`);
    halo.addColorStop(1, `rgba(${rgb},0)`);
    g.fillStyle = halo;
    g.fillRect(0, 0, size, size);
  }
  g.fillStyle = color;
  g.beginPath();
  g.arc(half, half, size * 0.11, 0, TAU);
  g.fill();
  return sprite;
}

export function createConstellation(canvas, random = Math.random) {
  const ctx = canvas.getContext("2d");
  const points = Array.from({ length: POINT_COUNT }, (_, i) => ({
    i,
    angle: random() * TAU,
    radius: 0.22 + random() * 0.72,
    speed: (0.00018 + random() * 0.0004) * (random() < 0.5 ? -1 : 1),
    x: 0,
    y: 0,
    offsetX: 0,
    offsetY: 0,
    velocityX: 0,
    velocityY: 0,
  }));
  const eased = { ...PARAMS.idle, ready: 0, level: 0 };
  const sprites = new Map();
  let clock = 0;
  let rotation = 0;
  let lastCutAt = 0;
  let lastKickAt = -Infinity;

  function spritesFor(themeId, theme) {
    if (!sprites.has(themeId)) {
      sprites.set(themeId, {
        dot: makeSprite(theme.dot, theme.glow),
        accent: makeSprite(theme.accent, theme.glow),
      });
    }
    return sprites.get(themeId);
  }

  function render(now, dt, view, themeId, theme) {
    const dpr = window.devicePixelRatio || 1;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const pixelWidth = Math.round(width * dpr);
    const pixelHeight = Math.round(height * dpr);
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) {
      canvas.width = pixelWidth;
      canvas.height = pixelHeight;
    }
    const u = unitScale(width, height);
    const cx = width / 2;
    const cy = height * 0.4;

    // Todo cambio se interpola: los puntos nunca saltan.
    const target = stateParams(view.state);
    const k = 1 - Math.exp(-dt / EASE_MS);
    for (const key of ["focus", "spin", "dim", "drift"]) eased[key] += (target[key] - eased[key]) * k;
    eased.ready += ((view.state === "ready" ? 1 : 0) - eased.ready) * k;
    eased.level += (view.level - eased.level) * Math.min(1, dt / 45);
    clock += dt * eased.drift;
    rotation += dt * eased.spin;
    const beat = (now % BEAT_MS) / BEAT_MS;
    const pulse = beatPulse(now) * eased.ready;

    // Corte: un solo impulso hacia afuera por cada cutAt nuevo, reciente y espaciado.
    if (view.cutAt !== lastCutAt) {
      const fires = shouldKick(now, view.cutAt, lastKickAt);
      lastCutAt = view.cutAt;
      if (fires) {
        lastKickAt = now;
        for (const p of points) {
          const dx = p.x - cx;
          const dy = p.y - cy;
          const distance = Math.hypot(dx, dy) || 1;
          const kick = (14 + random() * 18) * u;
          p.velocityX += (dx / distance) * kick;
          p.velocityY += (dy / distance) * kick;
        }
      }
    }

    for (const p of points) {
      const a = p.angle + clock * p.speed;
      const cloudX = Math.cos(a) * p.radius * CLOUD_RADIUS;
      const cloudY = Math.sin(p.angle * 1.3 + clock * p.speed * 0.8) * p.radius * CLOUD_RADIUS * 1.15;
      const ringAngle = (p.i / POINT_COUNT) * TAU + rotation;
      const ringRadius = RING_RADIUS
        * (1 + eased.level * 0.34 * Math.sin(p.i * 1.7 + now / 80) + 0.1 * pulse);
      const ringX = Math.cos(ringAngle) * ringRadius;
      const ringY = Math.sin(ringAngle) * ringRadius;
      // El impulso del corte vuelve solo a cero, como un resorte amortiguado.
      p.velocityX = (p.velocityX - p.offsetX * 0.06) * 0.86;
      p.velocityY = (p.velocityY - p.offsetY * 0.06) * 0.86;
      p.offsetX += p.velocityX;
      p.offsetY += p.velocityY;
      p.x = cx + (cloudX + (ringX - cloudX) * eased.focus) * u + p.offsetX;
      p.y = cy + (cloudY + (ringY - cloudY) * eased.focus) * u + p.offsetY;
    }

    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    // Onda de luz que suelta cada latido de "tiene algo".
    if (eased.ready > 0.01) {
      ctx.lineWidth = 2 * u;
      ctx.strokeStyle = `rgba(${hexToRgb(theme.accent)},${(1 - beat) * 0.5 * eased.ready * eased.dim})`;
      ctx.beginPath();
      ctx.arc(cx, cy, RING_RADIUS * (1 + beat * 1.1) * u, 0, TAU);
      ctx.stroke();
    }

    // Hilos entre puntos cercanos; se encienden con el latido.
    const reach = THREAD_REACH * u;
    const threadAlpha = (0.55 + 0.4 * pulse) * eased.dim;
    ctx.lineWidth = Math.max(1, 1.5 * u);
    for (let i = 0; i < POINT_COUNT; i += 1) {
      for (let j = i + 1; j < POINT_COUNT; j += 1) {
        const dx = points[i].x - points[j].x;
        const dy = points[i].y - points[j].y;
        if (dx > reach || dx < -reach || dy > reach || dy < -reach) continue;
        const distance = Math.hypot(dx, dy);
        if (distance >= reach) continue;
        ctx.strokeStyle = `rgba(${theme.line},${(1 - distance / reach) * threadAlpha})`;
        ctx.beginPath();
        ctx.moveTo(points[i].x, points[i].y);
        ctx.lineTo(points[j].x, points[j].y);
        ctx.stroke();
      }
    }

    // Puntos: el sprite normal se funde con el de acento cuando "tiene algo".
    const { dot, accent } = spritesFor(themeId, theme);
    const size = DOT_SIZE * u * (1 + 0.45 * eased.level + 0.8 * pulse);
    const half = size / 2;
    const layers = [[dot, eased.dim * (1 - eased.ready)], [accent, eased.dim * eased.ready]];
    for (const [sprite, alpha] of layers) {
      if (alpha < 0.01) continue;
      ctx.globalAlpha = alpha;
      for (const p of points) ctx.drawImage(sprite, p.x - half, p.y - half, size, size);
    }
    ctx.globalAlpha = 1;
  }

  return { render };
}
