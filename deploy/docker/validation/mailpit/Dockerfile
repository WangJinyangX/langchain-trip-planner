FROM axllent/mailpit:v1.35.1@sha256:1f1a10999bb1ff72519f4d2693b1e08d878dd90f3beeb6abb5ecf1889f960721
RUN apk upgrade --no-cache && apk add --no-cache 'busybox>=1.38.0-r13' && apk info -vv && /mailpit version
