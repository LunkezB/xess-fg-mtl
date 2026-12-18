# Proposed upstream changes

## Forward recorded XeSS compiler options

Target HHHHanasak1/xess-xmx-linux tools/cm-compile.sh at 8ef5dadf80f13290278ad57053abf075df75abcc. The old allowlist loses finalizer arguments and can introduce spills that CMK2 cannot accommodate. Apply the standalone patch in patches/compiler. Validate with `bash scripts/test-options.sh /absolute/patched/upstream "$(mktemp -d)"` and compare scratch metadata on private inputs. The 128 GRF exception remains. Review flag compatibility across other GPU families before merging.

## MinGW portability

Submit patches/shim/0001-mingw-port.patch separately. Validate both release and debug builds with the upstream toolchain, then compare the MSVC build. Keep DS2 behavior, tracing and telemetry separate from this portability proposal. No upstream submission has been made.
