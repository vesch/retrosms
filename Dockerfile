# The gammu build stage is taken from bnutzer/sms-gammu-gateway (Apache-2.0),
# see NOTICE. Alpine ships no current libGammu, and python-gammu has to be
# compiled against the same version, so gammu is built from a release tarball
# whose checksum is verified.
ARG PYTHON_VERSION=3.15

FROM python:${PYTHON_VERSION}-alpine AS gammu-builder

# Change together with PYTHON_GAMMU_VERSION below. The checksum is in the
# release list at https://github.com/gammu/gammu/releases/tag/${GAMMU_VERSION}
ARG GAMMU_VERSION=1.45.3
ARG GAMMU_SHA256=b5c3122ee0384e4a53d7e0a569a8010737ade3b0815fd6b19a34c514ca693e1b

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


FROM python:${PYTHON_VERSION}-alpine AS base

# Compiled against the libGammu built above, so change the two together.
# --no-binary keeps pip from taking the wheel, which carries a libGammu of its
# own.
ARG PYTHON_GAMMU_VERSION=3.5.2

RUN apk add --no-cache pkgconfig libusb gettext curl

COPY --from=gammu-builder /gammu-install/bin/ /usr/bin/
COPY --from=gammu-builder /gammu-install/lib/ /usr/lib/
COPY --from=gammu-builder /gammu-install/include/ /usr/include/

RUN apk add --no-cache --virtual .build-deps gcc musl-dev python3-dev \
    && pip install --no-cache-dir --no-binary python-gammu \
        python-gammu==${PYTHON_GAMMU_VERSION} \
    && apk del .build-deps

WORKDIR /app


# Not shipped. This stage runs the tests against the same libGammu the final
# image carries, and the build fails if a test fails.
FROM base AS test

COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt

COPY pytest.ini config.example.yaml ./
COPY retrosms/ /app/retrosms/
COPY tests/ /app/tests/
RUN python -m pytest -q


FROM base AS final

ARG IMAGE_VERSION=dev
ARG IMAGE_REVISION=unknown

LABEL org.opencontainers.image.title="retrosms" \
      org.opencontainers.image.description="An HTTP gateway for sending SMS through a GSM modem" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="${IMAGE_VERSION}" \
      org.opencontainers.image.revision="${IMAGE_REVISION}"

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# COPY keeps the file modes of the checkout, which a strict umask may have
# closed to the non-root user below.
COPY retrosms/ /app/retrosms/
RUN chmod -R a+rX /app

# The serial device usually belongs to the dialout group. Alpine's dialout is
# GID 20, the same as on Debian and Ubuntu; on a host where it differs, pass
# the device's group with --group-add. The container needs no root, no
# capabilities and no writable root filesystem.
RUN addgroup -g 3000 retrosms \
    && adduser -D -u 3000 -G retrosms retrosms \
    && addgroup retrosms dialout \
    && install -d -o retrosms -g retrosms /var/lib/retrosms
USER retrosms

ENV PYTHONUNBUFFERED=1 \
    RETROSMS_CONFIG=/etc/retrosms/config.yaml

EXPOSE 5000
ENTRYPOINT ["python", "-m", "retrosms"]
