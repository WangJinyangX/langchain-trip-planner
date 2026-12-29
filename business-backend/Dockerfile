FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS openssl-security
RUN apk upgrade --no-cache && apk add --no-cache alpine-sdk linux-headers perl
COPY --from=trip-alpine /openssl-backport /trip-openssl
RUN --mount=type=cache,id=trip-alpine-openssl-source,target=/sources,sharing=locked \
    sh /trip-openssl/build.sh

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS busybox-security
RUN apk upgrade --no-cache \
    && apk add --no-cache alpine-sdk linux-headers openssl-dev utmps-dev utmps-static perl zip
COPY --from=trip-alpine /busybox-backport /trip-busybox
RUN sh /trip-busybox/build.sh

FROM alpine:3.24@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf AS curl-maintenance
RUN apk upgrade --no-cache \
    && apk add --no-cache alpine-sdk git curl gnupg brotli-dev c-ares-dev libidn2-dev libpsl-dev \
       nghttp2-dev openssl-dev zlib-dev zstd-dev nghttp2 python3 groff perl
COPY --from=trip-alpine /curl-maintenance /trip-curl
RUN --mount=type=cache,id=trip-alpine-curl-maintenance-source,target=/sources,sharing=locked \
    sh /trip-curl/fetch-and-verify.sh --download
RUN --network=none --mount=type=cache,id=trip-alpine-curl-maintenance-source,target=/sources,sharing=locked \
    sh /trip-curl/build.sh

FROM scratch AS maven-inputs
ARG MAVEN_MIRROR_URL=https://repo.maven.apache.org/maven2
ADD --checksum=sha256:5af3b743dd8b876b5c45da33b676251e5f1687712644abb4ee519ca56e1d89ce ${MAVEN_MIRROR_URL}/org/apache/maven/apache-maven/3.9.16/apache-maven-3.9.16-bin.zip /maven.zip
ADD --checksum=sha256:b530942257fb935f8b2cfaa5f8eb5bd59c555fd8e8d01b8ce98912e077ea606c ${MAVEN_MIRROR_URL}/com/google/guava/guava/33.7.2-jre/guava-33.7.2-jre.jar /guava-33.7.2-jre.jar

FROM eclipse-temurin:21-jdk-alpine-3.24@sha256:c07bb82e004a166b5d3d63b84ad70e2e822f228505e2e0c0b8dfdc2890d22f13 AS build
ARG MAVEN_MIRROR_URL=https://repo.maven.apache.org/maven2
# This Java-only build uses javac, jar and BusyBox, without native linking or GPG.
RUN apk del --no-network binutils coreutils gnupg && apk upgrade --no-cache
# Maven's bundled Guava is outside the application dependency graph.
RUN --network=none --mount=type=bind,from=maven-inputs,target=/inputs \
    cd /usr/share && jar xf /inputs/maven.zip \
    && mv apache-maven-3.9.16 maven && chmod +x maven/bin/mvn \
    && cd maven/lib \
    && echo "dc573e1fca4fd5454f4a5fd3d7da2df03002876a4175bafc14a95980dd7713b3  guava-33.6.0-jre.jar" | sha256sum -c - \
    && rm guava-33.6.0-jre.jar && cp /inputs/guava-33.7.2-jre.jar .
ENV PATH="/usr/share/maven/bin:${PATH}"
WORKDIR /build
COPY pom.xml .
COPY .mvn/docker-settings.xml /tmp/maven-settings.xml
COPY src ./src
RUN --mount=type=cache,target=/root/.m2 mvn -s /tmp/maven-settings.xml -B -ntp -DskipTests package

FROM eclipse-temurin:21.0.13_9-jre-alpine-3.24@sha256:ac05c3c42b7c2f1a52c9bd52f01041fa1958231b15ebeae7420429cbc5baf474
RUN apk upgrade --no-cache && apk add --no-cache curl
COPY --from=busybox-security /out/ /tmp/trip-busybox/
RUN sh /tmp/trip-busybox/install.sh && rm -rf /tmp/trip-busybox
RUN --mount=type=bind,from=openssl-security,source=/out,target=/tmp/trip-openssl \
    sh /tmp/trip-openssl/install.sh
RUN --mount=type=bind,from=curl-maintenance,source=/out,target=/tmp/trip-curl \
    sh /tmp/trip-curl/install.sh
# The application uses PostgreSQL and Java's TLS stack. Temurin's download-time
# GPG tooling (including its SQLite keybox) and GNU CLI bundle are not runtime
# dependencies; retain BusyBox utilities and the curl health check.
RUN apk del --no-network gnupg coreutils \
    && test -z "$(apk --no-network info -e sqlite-libs gnupg coreutils)"
WORKDIR /app
# Alpine's empty ping group occupies 999; retain the deployed numeric identity.
RUN sed -i 's/^ping:x:999:$/trip:x:999:/' /etc/group \
    && adduser -S -D -H -u 999 -G trip trip \
    && mkdir -p /data/uploads && chown -R trip:trip /data
COPY --from=build /build/target/business-backend-1.0.0-SNAPSHOT.jar /app/app.jar
USER trip
EXPOSE 9000
ARG VCS_REF=unknown
LABEL org.opencontainers.image.revision=$VCS_REF \
      org.opencontainers.image.source="https://github.com/WangJinyangX/langchain-trip-planner"
ENTRYPOINT ["java", "-jar", "/app/app.jar"]
