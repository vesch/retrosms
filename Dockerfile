# The gammu build stage is taken from bnutzer/sms-gammu-gateway (Apache-2.0),
# see NOTICE. Alpine ships no current libGammu, and python-gammu has to be
# compiled against the same version, so gammu is built from a release tarball
# whose checksum is verified — the house rule for every downloaded binary.
FROM python:3-alpine AS gammu-builder

# Keep in lockstep with python-gammu in requirements.txt. The checksum is in
# the release list at https://github.com/gammu/gammu/releases/tag/${GAMMU_VERSION}
ARG GAMMU_VERSION=1.44.1
ARG GAMMU_SHA256=59876301ed7556c909b656b09c07d9d43ef167eba1ae976175710024188f053d

RUN apk add --no-cache \
	build-base cmake samurai linux-headers \
	bluez-dev curl-dev gettext-dev libusb-dev

ADD https://github.com/gammu/gammu/releases/download/${GAMMU_VERSION}/Gammu-${GAMMU_VERSION}.tar.gz /src/gammu.tar.gz
RUN echo "${GAMMU_SHA256}  /src/gammu.tar.gz" | sha256sum -c -

WORKDIR /src
RUN tar xzf gammu.tar.gz && mv Gammu-${GAMMU_VERSION} gammu

WORKDIR /src/gammu
RUN cmake -G Ninja -B build \
		-DCMAKE_BUILD_TYPE=None \
		-DBUILD_SHARED_LIBS=ON \
		-DCMAKE_INSTALL_PREFIX=/usr \
		-DWITH_BLUETOOTH=OFF \
		-DWITH_IRDA=OFF \
		-DWITH_NOKIA_SUPPORT=OFF \
		-DLIBINTL_LIBRARIES=intl \
	&& cmake --build build \
	&& cmake --install build --prefix=/gammu-install


FROM python:3-alpine AS base

RUN apk add --no-cache pkgconfig libusb gettext curl

COPY --from=gammu-builder /gammu-install/bin/ /usr/bin/
COPY --from=gammu-builder /gammu-install/lib/ /usr/lib/
COPY --from=gammu-builder /gammu-install/include/ /usr/include/


# Never shipped: a stage CI builds so the gammu-dependent tests run against the
# same libGammu the final image carries. The build fails if they do.
FROM base AS test

WORKDIR /app
COPY requirements.txt .
RUN apk add --no-cache --virtual .build-deps gcc musl-dev python3-dev \
    && pip install --no-cache-dir -r requirements.txt pytest \
    && apk del .build-deps

COPY pytest.ini .
COPY retrosms/ /app/retrosms/
COPY tests/ /app/tests/
RUN python -m pytest -q


FROM base AS final

ARG IMAGE_VERSION=dev
ARG IMAGE_REVISION=unknown
ARG IMAGE_CREATED=unknown

LABEL org.opencontainers.image.title="retrosms" \
      org.opencontainers.image.description="HTTP front end for a GSM modem: send and receive SMS over JSON" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${IMAGE_VERSION}" \
      org.opencontainers.image.revision="${IMAGE_REVISION}" \
      org.opencontainers.image.created="${IMAGE_CREATED}"

WORKDIR /app
COPY requirements.txt .
RUN apk add --no-cache --virtual .build-deps gcc musl-dev python3-dev \
    && pip install --no-cache-dir -r requirements.txt \
    && apk del .build-deps

COPY retrosms/ /app/retrosms/

# 20 is Alpine's dialout group, which owns the serial device. The container
# needs no root: with the device passed in, cap_drop ALL and a read-only root
# filesystem are enough — set those in the compose project, not here.
RUN addgroup -g 3000 retrosms \
    && adduser -D -u 3000 -G retrosms retrosms \
    && addgroup retrosms dialout
USER retrosms

ENV PYTHONUNBUFFERED=1 \
    RETROSMS_CONFIG=/etc/retrosms/config.yaml

EXPOSE 5000
ENTRYPOINT ["python", "-m", "retrosms"]
