ARG OSRM_IMAGE=ghcr.io/project-osrm/osrm-backend:v6.0.0@sha256:729461bcc9ae9e6aafa92c0f93db9b060a32e85d5e72092c01ae4a4a9f1eb564
FROM ${OSRM_IMAGE}

WORKDIR /data
COPY --chown=10001:10001 kasimov.osm.pbf kasimov.sha256 ./
RUN chown 10001:10001 /data
USER 10001:10001
RUN sha256sum -c kasimov.sha256 \
    && osrm-extract -p /opt/car.lua kasimov.osm.pbf \
    && osrm-partition kasimov.osrm \
    && osrm-customize kasimov.osrm

EXPOSE 5000
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
    CMD wget -qO- 'http://127.0.0.1:5000/route/v1/driving/41.3891433,54.9370969;41.4095532,54.9470105?overview=false' | grep -q '"code":"Ok"'
CMD ["osrm-routed", "--algorithm", "mld", "--threads", "2", "--verbosity", "ERROR", "/data/kasimov.osrm"]
