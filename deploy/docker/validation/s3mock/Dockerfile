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

FROM scratch AS maven-inputs
ADD --checksum=sha256:2de8fb0ea3128cf57d070602a2aa05821647943e1e09bd36f29eb1f7b2bd935d https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/3.10.3/apache-maven-3.10.3-bin.zip /maven.zip

FROM eclipse-temurin:21-jdk-alpine-3.24@sha256:c07bb82e004a166b5d3d63b84ad70e2e822f228505e2e0c0b8dfdc2890d22f13 AS java
RUN apk del --no-network binutils coreutils gnupg && apk upgrade --no-cache

RUN --network=none --mount=type=bind,from=busybox-security,source=/out,target=/tmp/trip-busybox \
    sh /tmp/trip-busybox/install.sh
RUN --network=none --mount=type=bind,from=openssl-security,source=/out,target=/tmp/trip-openssl \
    sh /tmp/trip-openssl/install.sh

FROM java AS build
RUN --network=none --mount=type=bind,from=maven-inputs,target=/inputs \
    cd /usr/share && jar xf /inputs/maven.zip \
    && mv apache-maven-3.10.3 maven && chmod +x maven/bin/mvn
WORKDIR /build
COPY pom.xml dependencies.sha256 ./
RUN /usr/share/maven/bin/mvn -B -C -ntp -Daether.connector.basic.downstreamThreads=1 org.apache.maven.plugins:maven-dependency-plugin:copy-dependencies \
    -DincludeScope=runtime -DoutputDirectory=/opt/s3mock/lib
RUN --network=none cd /opt/s3mock/lib \
    && test "$(find . -type f | wc -l)" -eq "$(wc -l < /build/dependencies.sha256)" \
    && sha256sum *.jar > /tmp/actual \
    && LC_ALL=C sort /tmp/actual > /tmp/jars \
    && LC_ALL=C sort /build/dependencies.sha256 > /tmp/locked \
    && cmp /tmp/jars /tmp/locked

FROM java
COPY --from=build /opt/s3mock/lib /opt/s3mock/lib
USER 1000:1000
ENTRYPOINT ["java", "-Xmx260m", "-cp", "/opt/s3mock/lib/*", "com.adobe.testing.s3mock.S3MockApplication"]
