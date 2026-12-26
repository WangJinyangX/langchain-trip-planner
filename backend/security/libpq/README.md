# PostgreSQL client library in the Agent

The Agent uses the pure Python implementation of Psycopg with a shared libpq. The current Linux amd64 package is a downstream build of the Debian PostgreSQL 17.12 source, `17.12-0+deb13u1+trip1`. It supports the project's TCP connections, SCRAM password authentication and OpenSSL TLS. LDAP service lookup, Kerberos and GSSAPI authentication are outside this deployment profile. PostgreSQL server packaging is independent.

The [Agent Dockerfile](../../Dockerfile) builds the package in a separate stage. Its [source checksums](inputs.sha256) cover the Debian descriptor, the unchanged PostgreSQL archive and Debian packaging. [The build](build.sh) verifies each file against both the pins and APT's authenticated source index. It uses the Debian patch series. A separate developer signature on the descriptor is not asserted. The downstream package preserves the source name and version, identifies its own binary revision and includes upstream and Debian notices.

Rebuild from the project checkout with `docker build --target libpq-client -f backend/Dockerfile backend`. The client must expose `libpq.so.5` and link only glibc, libm, libcrypto and libssl. The runtime ABI check verifies the installed package, driver and client versions. The PostgreSQL integration jobs check real authentication and storage operations separately.
