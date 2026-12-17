# Contexto de build: la raíz del repo (necesita overlay/index.html).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY portal/requirements.txt .
RUN pip install --root-user-action=ignore -r requirements.txt

COPY portal/dori_portal ./dori_portal
COPY overlay/index.html ./overlay/index.html
COPY personas/dori.md ./personas/dori.md

# Usuario sin privilegios; /data es el único lugar donde puede escribir. Sin --system:
# con --system useradd elige un uid de rango de sistema y avisa que 10001 se lo pasa.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin dori \
    && mkdir /data && chown dori /data \
    && mkdir -p /data/imagenes && chown dori /data/imagenes
USER 10001
EXPOSE 8000

# --no-proxy-headers: la app ya lee la IP real de X-Real-IP a mano (app.py) y arma
# todas sus redirecciones con rutas relativas, nunca con el host/esquema de la
# request. No hay nada que dependa de que uvicorn reescriba request.client/scheme a
# partir de cabeceras de proxy, así que no hace falta confiar en ellas (y no
# confiarlas es lo seguro por defecto).
# --limit-concurrency 32: tope de respaldo contra el pool de hilos de anyio (C1). El
# límite de verdad para el gasto de memoria es DORI_PORTAL_HASH_CONCURRENCY (un
# semáforo dentro de la app, que espera en vez de fallar); este es un segundo freno más
# grosero, para devolver 503 antes que encolar sin fin si algo más además del hasheo
# satura el pool de requests concurrentes.
CMD ["uvicorn", "--factory", "dori_portal.app:build", "--host", "0.0.0.0", "--port", "8000", \
     "--no-proxy-headers", "--no-server-header", "--limit-concurrency", "32"]
