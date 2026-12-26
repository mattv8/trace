#!/bin/sh
set -eu

export LC_ALL=C TZ=UTC ZERO_AR_DATE=1
SOURCE_DATE_EPOCH="$(python3 -c 'import json; print(json.load(open("/source.lock", encoding="utf-8"))["ngspice"]["source_date_epoch"])')"
export SOURCE_DATE_EPOCH

(cd /ngspice-source && sh ./autogen.sh)

case "$(uname -m)" in
  x86_64)
    arch_flags="-march=x86-64 -mtune=generic"
    interp="ld-linux-x86-64.so.2"
    ;;
  aarch64|arm64)
    arch_flags="-march=armv8-a -mtune=generic"
    interp="ld-linux-aarch64.so.1"
    ;;
  *)
    echo "unsupported machine: $(uname -m)" >&2
    exit 1
    ;;
esac

printf '*link:\n+ %%{!shared:-dynamic-linker /opt/ngspice/lib/%s} --disable-new-dtags -rpath /opt/ngspice/lib --build-id=sha1\n' "$interp" > /ngspice.specs
common_flags="$arch_flags -O2 -ffile-prefix-map=/ngspice-source=. -ffile-prefix-map=/ngspice-build=. -fstack-protector-strong -Wformat -Werror=format-security -Wdate-time -D_FORTIFY_SOURCE=2 -specs=/ngspice.specs"

/ngspice-source/configure \
  --prefix=/opt/ngspice \
  --enable-cider \
  --enable-klu \
  --disable-maintainer-mode \
  --enable-openmp \
  --enable-osdi \
  --enable-pss \
  --enable-xspice \
  --disable-adms \
  --disable-debug \
  --without-x \
  --without-fftw3 \
  --with-readline=no \
  --with-editline=yes \
  CFLAGS="$common_flags" \
  CXXFLAGS="$common_flags" \
  LDFLAGS="-Wl,-z,relro -Wl,-z,now -specs=/ngspice.specs"

make -j4
make install

rm -rf /opt/ngspice/include /opt/ngspice/share/man /opt/ngspice/lib/pkgconfig
find /opt/ngspice -type f \( -name '*.a' -o -name '*.la' \) -delete
strip --remove-section=.comment --remove-section=.note /opt/ngspice/bin/ngspice
find /opt/ngspice/lib/ngspice -type f \( -name '*.cm' -o -name '*.so' -o -name '*.vpi' \) \
  -exec strip --strip-unneeded --remove-section=.comment --remove-section=.note {} +
chmod 0755 /opt/ngspice/bin/ngspice "/opt/ngspice/lib/$interp"
find /opt/ngspice/lib -maxdepth 1 -type f ! -name 'ld-linux-*' -exec chmod 0644 {} +
find /opt/ngspice/lib/ngspice -type f -exec chmod 0644 {} +
find /opt/ngspice/share/ngspice -type f -exec chmod 0644 {} +

cp /ngspice-source/COPYING /opt/ngspice-licenses/COPYING
cp /source.lock /opt/ngspice-licenses/source.lock
