// Medidor para el HUD. Cuenta frames por segundo cerrado y recuerda el mínimo de
// los últimos windowSeconds: el mínimo es lo que decide si el overlay aguanta
// con OBS encodeando, no el promedio.
export function createFpsMeter(windowSeconds = 10) {
  const seconds = [];
  let bucketStart = null;
  let frames = 0;
  let fps = 0;
  return {
    tick(now) {
      if (bucketStart === null) {
        bucketStart = now;
        return { fps: 0, min: 0 };
      }
      frames += 1;
      const elapsed = now - bucketStart;
      if (elapsed >= 1000) {
        fps = Math.round((frames * 1000) / elapsed);
        seconds.push(fps);
        if (seconds.length > windowSeconds) seconds.shift();
        bucketStart = now;
        frames = 0;
      }
      return { fps, min: seconds.length ? Math.min(...seconds) : 0 };
    },
  };
}
