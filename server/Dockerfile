# syntax=docker/dockerfile:1
# server/build.sh builds the engine for the requested Linux architecture first.
ARG ENGINE_IMAGE=mobile-slicer-engine:local
FROM ${ENGINE_IMAGE} AS source
WORKDIR /source/mobile-slicer
# Dockerfile.dockerignore is a positive list. Never add runtime keys, .env,
# personal projects, repository metadata or local build folders to this layer.
COPY . .
RUN cp Core/generated/BambuFilamentIds.hpp /tmp/BambuFilamentIds.hpp \
 && cp server/fields.json /tmp/fields.json \
 && python3 -B -m server.regenerate_assets > /tmp/slicer-asset-generation.log \
 && cmp Core/generated/BambuFilamentIds.hpp /tmp/BambuFilamentIds.hpp \
 && cmp server/fields.json /tmp/fields.json \
 && rm resources/lib/domain/generated_printers.dart resources/lib/services/portable_fields.g.dart \
 && mkdir -p Build/downloads \
 && cp /opt/engine/sources/* Build/downloads/ \
 && tar -C /source -czf /tmp/slicer-source.tar.gz mobile-slicer

FROM ${ENGINE_IMAGE}
ARG SERVER_VERSION=development
LABEL org.opencontainers.image.version="${SERVER_VERSION}" \
      org.opencontainers.image.source="https://github.com/SvenCarstensen/Mobile-Slicer-Core" \
      org.opencontainers.image.title="Mobile Slicer server" \
      org.opencontainers.image.licenses="AGPL-3.0-only"
COPY --from=source /tmp/slicer-source.tar.gz /opt/slicer-source.tar.gz
COPY server/protocol.py server/service.py server/worker.py server/smoke_test.py /opt/server/
COPY --from=source /source/mobile-slicer/resources/assets/profiles/*.json /opt/slicer-assets/
COPY --from=source /source/mobile-slicer/resources/assets/l10n/*.json /opt/slicer-assets/
COPY --from=source /source/mobile-slicer/server/fields.json /opt/slicer-assets/
WORKDIR /opt/server
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=6s --start-period=10s --retries=3 \
  CMD python3 -c "from service import configured_token; from http.client import HTTPConnection; c=HTTPConnection('127.0.0.1',8080,timeout=4); c.request('GET','/v1/health',headers={'Authorization':'Bearer '+configured_token()}); raise SystemExit(c.getresponse().status!=200)"
ENTRYPOINT ["python3","-B","/opt/server/service.py"]
