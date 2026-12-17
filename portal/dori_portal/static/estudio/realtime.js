// WebRTC contra OpenAI Realtime, según su guía: la clave efímera viene del servidor del
// portal y sirve una sola vez. Acá no hay política: conectar, mandar, recibir, cerrar.

// `timeoutMs` es el mismo turn_timeout_s que ya corre en estudio.js: si el canal de datos
// no abre a tiempo, connect() se rinde solo en vez de quedar colgado hasta que el timer
// externo lo note (revisión ronda 1, Important 5).
// Escucha barata (spec §4): la misma función arma las DOS sesiones de un programa.
// - La de transcripción (la que oye) va con `micStream` y sin `audioElement` ni `model`:
//   manda audio, no recibe nada, y su configuración ya viaja dentro de su clave.
// - La de voz (la que habla) va con `audioElement` y `model`, y SIN `micStream`: se le
//   agrega un transceiver `sendrecv` SIN pista para que la negociación traiga la de
//   bajada sin mandar un solo byte de audio de entrada — de ahí sale el ahorro.
//   Conversación por botón (spec 2026-09-20 §2): el transceiver ya no es `recvonly`
//   justamente para poder meterle el micrófono en caliente (`replaceTrack`, abajo)
//   cuando el operador abre la conversación, sin renegociar la sesión entera. Sin
//   pista no sale RTP: fuera de la conversación cuesta lo mismo que antes.
export async function connect({
  clientSecret, callsUrl, model, micStream, audioElement, onEvent, onTrack, onConnectionState, timeoutMs,
}) {
  const pc = new RTCPeerConnection();
  // Solo la sesión dueña del micrófono lo cierra: la de voz nunca lo tocó.
  const stopMic = () => { if (micStream) micStream.getTracks().forEach((track) => track.stop()); };
  // Cerrar la sesión a propósito también dispara el "close" del canal: esta marca
  // distingue ese cierre (normal) del que manda OpenAI cuando la sesión vence.
  let closedByUs = false;
  try {
    if (audioElement) {
      pc.ontrack = (event) => {
        audioElement.srcObject = event.streams[0];
        if (onTrack) onTrack(event.streams[0]);
      };
    }
    // `sender` solo existe en la sesión de voz: es por donde entra (y sale) el
    // micrófono cuando se abre o se cierra una conversación.
    let sender = null;
    if (micStream) micStream.getAudioTracks().forEach((track) => pc.addTrack(track, micStream));
    else {
      const transceiver = pc.addTransceiver("audio", { direction: "sendrecv" });
      sender = transceiver && transceiver.sender ? transceiver.sender : null;
      // Arranca sin pista: la sesión negocia el canal de subida pero no manda nada.
      if (sender && sender.replaceTrack) sender.replaceTrack(null);
    }
    const channel = pc.createDataChannel("oai-events");
    channel.addEventListener("message", (message) => {
      try { onEvent(JSON.parse(message.data)); } catch { /* un mensaje roto no tira la sesión */ }
    });
    // I1: OpenAI cierra toda sesión Realtime a los 60 minutos, y lo hace cerrando el
    // canal de datos — el `pc.connectionState` puede tardar bastante más en moverse (o
    // no moverse nunca, si el transporte sigue vivo). Sin esto, a la hora de programa
    // la sesión quedaba muda sin que nadie se enterara. Se avisa como una caída más;
    // el cierre propio (close(), más abajo) no cuenta: ese no es una falla.
    channel.addEventListener("close", () => {
      if (!closedByUs && onConnectionState) onConnectionState("failed");
    });

    const opened = new Promise((resolve, reject) => {
      channel.addEventListener("open", resolve, { once: true });
      channel.addEventListener("error", () => reject(new Error("el canal de datos falló")), { once: true });
      pc.addEventListener("connectionstatechange", () => {
        // "closed" es nuestro propio close(), no una falla: solo "failed" rechaza.
        if (pc.connectionState === "failed") reject(new Error("la conexión WebRTC falló"));
      });
    });
    // Ronda 2: notifica CADA cambio de pc.connectionState, no solo durante el
    // handshake inicial (el listener de arriba solo vive para resolver/rechazar
    // `opened`, una vez). Es cómo estudio.js detecta una caída DESPUÉS de que la
    // sesión ya está abierta — antes usaba `track.onended` del audio remoto, una
    // aproximación que el propio código admitía como tal; connectionstatechange es
    // la señal real de WebRTC. Quien escucha decide qué estados le importan
    // ("disconnected"/"failed" son caída; "closed" es su propio close()).
    if (onConnectionState) {
      pc.addEventListener("connectionstatechange", () => onConnectionState(pc.connectionState));
    }
    // Si el timeout de abajo gana la carrera, `opened` igual puede rechazar más tarde
    // (canal que nunca abrió): sin este catch, node/el navegador lo reportan como
    // rechazo no manejado aunque el error ya se haya resuelto por otra vía.
    opened.catch(() => {});

    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    // Sin `model` (la sesión de transcripción) la URL va pelada: el modelo ya está
    // fijado del lado del servidor, dentro de la clave efímera.
    const url = model ? `${callsUrl}?model=${encodeURIComponent(model)}` : callsUrl;
    const response = await fetch(url, {
      method: "POST",
      body: offer.sdp,
      headers: { Authorization: `Bearer ${clientSecret}`, "Content-Type": "application/sdp" },
    });
    if (!response.ok) {
      // Nunca el cuerpo: puede repetir la clave.
      throw new Error(`OpenAI rechazó la conexión (${response.status})`);
    }
    await pc.setRemoteDescription({ type: "answer", sdp: await response.text() });

    let timeoutId;
    try {
      const withTimeout = timeoutMs
        ? Promise.race([
            opened,
            new Promise((_, reject) => {
              timeoutId = setTimeout(() => reject(new Error("OpenAI no abrió el canal a tiempo")), timeoutMs);
            }),
          ])
        : opened;
      await withTimeout;
    } finally {
      clearTimeout(timeoutId);
    }

    return {
      send(event) { if (channel.readyState === "open") channel.send(JSON.stringify(event)); },
      // Mete o saca el micrófono de esta sesión sin renegociar (conversación por botón,
      // spec §2). En la sesión de transcripción no hay `sender`: nunca se llama.
      replaceTrack(track) {
        if (!sender || !sender.replaceTrack) return;
        // Un `replaceTrack` puede rechazar (la sesión ya se cerró): el audio de la
        // conversación no puede tirar abajo el glue por una promesa sin manejar.
        const result = sender.replaceTrack(track);
        if (result && typeof result.catch === "function") result.catch(() => {});
      },
      close() {
        closedByUs = true;
        try { channel.close(); } catch { /* ya cerrado */ }
        pc.close();
        stopMic();
      },
    };
  } catch (error) {
    // Cualquier falla acá (offer, fetch, setRemoteDescription, timeout...) no puede dejar
    // el micrófono abierto ni la conexión a medio armar (Important 3, ronda 1). El
    // cierre es nuestro: el "close" del canal que provoca no es un aviso de caída.
    closedByUs = true;
    pc.close();
    stopMic();
    throw error;
  }
}
