# SuperELF

SuperELF packages builds of the same command for different operating systems
and CPU architectures. A small `/bin/sh` launcher selects the matching ELF
at runtime. The original executables stay intact.

## Quick start

The builder requires Python 3.7+ and its standard library. Start with two
Linux builds of the same program, one for x86-64 and one for ARM64.

```sh
./superelf -o hello hello-x86_64 hello-aarch64
./hello 'two words'
```

Copy `hello` as a binary file and preserve its executable bit. Run it from
a file so the launcher can reopen it using `$0`.

## License

- **Builder** — SuperELF is licensed under the
  [GNU General Public License v3.0](LICENSE).
- **Generated launchers** — The shell scripts in all three layouts are
  dedicated to the public domain under
  [CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/).
  Each script includes the full CC0 text as comments.
- **Bundled ELF files** — Each executable retains its original license.

## Choose a layout

| Option | Output | How to run | Writable storage at runtime |
| --- | --- | --- | --- |
| Default | One executable | `./hello` | None on Linux with in-memory execution. Only the extraction fallback needs writable storage. |
| `--split` | Directory of ELFs and a launcher | `./hello-dir/run` | None |
| `--iso` | One executable Rock Ridge ISO | `./hello.iso` or the mounted `run` | Same as default when run directly, none when mounted |

**The default bundle can run on a fully read-only Linux system** when the
kernel and an installed runtime support [in-memory execution](#runtime-behavior).
If the launcher falls back to extraction, it needs a writable directory
that allows execution.

For read-only hosts without that support, use `--split` or mount an ISO
with execution enabled. Both run the selected ELF directly using `/bin/sh`,
`uname` and `dirname`. The application itself may need writable storage.

```sh
./superelf --split -o hello-dir Linux=hello-linux FreeBSD=hello-freebsd
./hello-dir/run 'two words'
```

Keep the directory intact when copying it. To distribute the same layout
as one mountable file, install `xorriso` on the build host and run

```sh
./superelf --iso -o hello.iso Linux=hello-linux FreeBSD=hello-freebsd
```

After mounting the image at `/mnt/hello`, run `/mnt/hello/run`. Mounting
may require administrator privileges.

## Specify targets

```text
./superelf -o OUTPUT [--os OS] [--split | --iso] [OS=]ELF ...
```

Supply one executable or PIE per OS and architecture pair. SuperELF reads
the CPU type, word size and byte order from the ELF header. It determines
the operating system in this order.

1. A prefix such as `NetBSD=` applies to that input only.
2. `--os` applies to all unlabelled inputs.
3. The ELF OS ABI tag identifies FreeBSD, NetBSD, OpenBSD, Solaris, HP-UX
   or Linux. Generic System V and unknown tags default to Linux.

Use the exact, case-sensitive output of `uname -s` for OS names. Label
generic non-Linux ELFs explicitly. For example, this bundles two FreeBSD
builds and one NetBSD build.

```sh
./superelf -o hello --os FreeBSD \
    freebsd/amd64/hello freebsd/arm64/hello NetBSD=netbsd/amd64/hello
```

Prefix a filename containing `=` with `./`. Each input must already be
compiled for the target. SuperELF does not authenticate binaries, so use
trusted inputs and bundles.

## Runtime behavior

The launcher matches `uname -s` and `uname -m`, preferring `uname -p` on BSD
and `isainfo -n` on SunOS when available. It forwards arguments and standard
streams and returns the program’s exit status. **Exit status 126** can mean
there is no matching target or temporary extraction failed.

- **Linux** can run a unified bundle from memory when a compatible runtime
  and kernel support are available. The launcher checks Python, Perl, Ruby
  and LuaJIT in order. An installed interpreter alone does not guarantee
  support. Once a loader starts, the launcher reports failures directly
  to avoid running the program twice.
- **File extraction** is the default on other systems and the fallback on
  Linux. Older shells such as Heirloom sh take this path directly.

Programs see the bundle path as `argv[0]` for memory execution, the temporary
path after extraction, or the sibling ELF path in a split or mounted layout.

### Extraction locations

Set `SUPERELF_SHM_DIR` to an absolute path to override the first choice.
Otherwise the launcher uses the following platform defaults.

| System | Preferred directory |
| --- | --- |
| Linux | `/dev/shm` |
| NetBSD | `/var/shm` |
| DragonFly BSD | `/var/run/shm` |
| FreeBSD and OpenBSD | `/tmp` when `mount` reports tmpfs or mfs |
| Solaris and illumos | `/tmp` when `df -n` reports tmpfs |

If no preferred directory is available, or extraction there fails, SuperELF
uses `$TMPDIR` (default `/tmp`). This can write to disk. The launcher checks
the extracted size and execute permission before starting the program.
It never retries after launch. If neither location works, it exits with 126.

Extraction uses `mkdir`, `dd`, `test`, `wc`, `chmod`, `rm` and `rmdir`.
The launcher removes its private directory on normal exit. Forced
termination can leave files behind.

### Compatibility

The `TARGETS` table in `superelf` covers x86, ARM, RISC-V, PowerPC, S/390,
LoongArch64, SPARC, IA-64 and m68k variants. Dispatch cannot distinguish
libc versions, ARM float ABIs or optional CPU instructions. Dynamically
linked builds need the matching loader and libraries on the host.

## Testing

Run the suite on Linux with a C compiler, GNU binutils and an ELF `/bin/cat`.

```sh
python3 -B -m unittest -v
```

| Optional setting or tool | Coverage |
| --- | --- |
| `LEGACY_SH=/path/to/sh` | An additional Bourne shell |
| `TEST_LINUX32=1` | Both packing orders on x86-64 with `linux32` and i386 execution enabled |
| Bubblewrap | Read-only execution and fallback failure |
| `xorriso` and `bsdtar` | Hybrid ISO contents and dispatch |

Mixed-system tests simulate host identification on Linux. Test each build
on its target OS to verify ABI and library compatibility.
