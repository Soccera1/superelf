import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import unittest


BUILDER = Path(__file__).resolve().with_name("superelf")


class SuperELF(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory(prefix="superelf tests ")
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.bundle = self.root / "fat program"
        self.tmp = self.root / "scratch *"
        self.tmp.mkdir()
        self.env = dict(os.environ, SUPERELF_SHM_DIR=str(self.tmp))
        self.probe = self.root / "probe"

        self.compile_probe(self.probe)

    def compile_probe(self, path, label=""):
        subprocess.run(["cc", f'-DLABEL="{label}"', "-x", "c", "-", "-o", path], check=True,
                       input=br"""
#include <stdio.h>
int main(int argc, char **argv) {
    fputs(LABEL, stdout);
    for (int i = 1; i < argc; i++)
        printf("<%s>", argv[i]);
    return getchar();
}
""")

    def pack(self, *inputs, check=True):
        return subprocess.run([BUILDER, "-o", self.bundle, *inputs],
                              check=check, capture_output=True)

    def launch(self, *args, shell=()):
        result = subprocess.run([*shell, self.bundle, *args], env=self.env,
                                input=b"%", capture_output=True)
        self.assertEqual(list(self.tmp.iterdir()), [])
        return result

    def test_shells(self):
        self.pack(self.probe)
        self.check_shells()

    def test_split_shells(self):
        self.pack("--split", self.probe)
        self.bundle = self.bundle / "run"
        self.check_shells()

    def test_linux_without_python(self):
        self.pack(self.probe)
        tools = self.root / "tools"
        tools.mkdir()
        for name in ["uname", "dd", "wc", "chmod", "mkdir", "rm", "rmdir", "test"]:
            (tools / name).symlink_to(shutil.which(name))
        self.env["PATH"] = str(tools)
        self.check_shells()

    @unittest.skipUnless(shutil.which("bwrap"), "requires bubblewrap")
    def test_shared_memory_default(self):
        self.pack("NetBSD=/bin/readlink", "DragonFly=/bin/readlink")
        self.env.pop("SUPERELF_SHM_DIR")
        self.env["TMPDIR"] = str(self.tmp)
        sandbox = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev",
                   "--bind", self.tmp, self.tmp, "--tmpfs", "/var"]
        check = subprocess.run([*sandbox, "true"], capture_output=True)
        if check.returncode:
            self.skipTest(check.stderr.decode())
        verify = """
        "$1" /proc/self/exe
        result=$?
        test -z "`ls -A "$2"`" || exit 1
        exit "$result"
        """
        for system, path in [("NetBSD", "/var/shm"), ("DragonFly", "/var/run/shm")]:
            self.simulate_host(system, platform.machine())
            for readonly in [False, True]:
                with self.subTest(system=system, readonly=readonly):
                    shell = [*sandbox, "--tmpfs", path]
                    if readonly:
                        shell.extend(["--remount-ro", path])
                    result = self.launch(path, shell=[*shell, "sh", "-c", verify, "check"])
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stderr, b"")
                    expected = self.tmp if readonly else Path(path)
                    self.assertEqual(Path(result.stdout.decode().strip()).parent.parent, expected)

    def test_temp_directory_fallback(self):
        self.pack("FreeBSD=/bin/readlink", "OpenBSD=/bin/readlink", "SunOS=/bin/readlink")
        self.env["TMPDIR"] = str(self.tmp)
        self.env.pop("SUPERELF_SHM_DIR")
        for command in ["df", "mount"]:
            tool = self.root / command
            tool.write_text('#!/bin/sh\necho "$TEST_MOUNT"\n')
            tool.chmod(0o755)
        for system, listing in [("FreeBSD", "tmpfs on /tmp (tmpfs, local)"),
                                ("OpenBSD", "mfs:12 on /tmp (mfs, local)"),
                                ("SunOS", "/tmp : tmpfs")]:
            self.simulate_host(system, platform.machine())
            for report, expected in [("", self.tmp), (listing, Path("/tmp"))]:
                with self.subTest(system=system, report=report):
                    self.env["TEST_MOUNT"] = report
                    result = self.launch("/proc/self/exe")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(Path(result.stdout.decode().strip()).parent.parent, expected)

    def test_no_storage(self):
        self.pack(f"NetBSD={self.probe}")
        self.simulate_host("NetBSD", platform.machine())
        self.env.update(SUPERELF_SHM_DIR=str(self.root / "missing"),
                        TMPDIR=str(self.root / "also missing"))
        result = self.launch()
        self.assertEqual(result.returncode, 126)
        self.assertIn(b"no usable storage", result.stderr)

    @unittest.skipUnless(os.environ.get("LEGACY_SH"), "requires a legacy Bourne shell")
    def test_legacy_mixed_fallback(self):
        other = self.root / "other"
        self.compile_probe(other, "BSD")
        self.pack(f"Linux={self.probe}", f"NetBSD={other}")
        self.simulate_host("NetBSD", platform.machine())
        for args, expected in [([], b"BSD"), (["", "a b"], b"BSD<><a b>")]:
            with self.subTest(args=args):
                result = self.launch(*args, shell=[os.environ["LEGACY_SH"]])
                self.assertEqual(result.returncode, 37, result.stderr)
                self.assertEqual(result.stdout, expected)
                self.assertEqual(result.stderr, b"")

    def test_linux_memory_fallbacks(self):
        self.pack(self.probe)
        for name in ["python3", "perl", "ruby", "luajit"]:
            executable = shutil.which(name)
            if executable is None:
                continue
            with self.subTest(interpreter=name):
                tools = self.root / f"tools-{name}"
                tools.mkdir()
                (tools / "uname").symlink_to(shutil.which("uname"))
                (tools / name).symlink_to(executable)
                self.env["PATH"] = str(tools)
                for args in [[], ["", "two words", "*", "a\nb", "-n", "'$"]]:
                    with self.subTest(interpreter=name, args=args):
                        result = self.launch(*args)
                        self.assertEqual(result.returncode, 37, result.stderr)
                        self.assertEqual(result.stderr, b"")
                        self.assertEqual(result.stdout,
                                         "".join(f"<{a}>" for a in args).encode())

    def check_shells(self):
        shells = [[], ["sh"], ["dash"], ["bash", "--posix"], ["ksh"],
                  ["zsh"], ["busybox", "ash"]]
        if "LEGACY_SH" in os.environ:
            shells.append([os.environ["LEGACY_SH"]])
        for shell in shells:
            if shell:
                executable = shutil.which(shell[0])
                if executable is None:
                    continue
                shell[0] = executable
            for args in [[], ["", "two words", "*", "a\nb", "-n", "'$"]]:
                with self.subTest(shell=shell, args=args):
                    result = self.launch(*args, shell=shell)
                    self.assertEqual(result.returncode, 37, result.stderr)
                    self.assertEqual(result.stderr, b"")
                    self.assertEqual(result.stdout, "".join(f"<{a}>" for a in args).encode())

    def test_reject_inputs(self):
        self.bundle.write_bytes(b"keep")
        for inputs in [(self.probe, self.probe), (__file__,), (self.bundle,)]:
            self.assertNotEqual(self.pack(*inputs, check=False).returncode, 0)
            self.assertEqual(self.bundle.read_bytes(), b"keep")

    def test_wrong_system(self):
        self.pack("--os", "Other", self.probe)
        self.assertEqual(self.launch().returncode, 126)

    def test_target_specific_sections(self):
        def header():
            return self.bundle.read_bytes().split(b"\x7fELF", 1)[0].decode("ascii")

        self.pack(f"Linux={self.probe}")
        linux = header()
        self.assertIn("memfd_create", linux)
        self.assertIn("SUPERELF_SHM_DIR", linux)
        self.assertIn("shm=/dev/shm", linux)
        self.assertNotIn("/var/shm", linux)
        for unused in ["uname -p", "BSD", "isainfo", "SunOS", "count=1 |"]:
            self.assertNotIn(unused, linux)

        self.pack(f"FreeBSD={self.probe}")
        bsd = header()
        self.assertIn("uname -p", bsd)
        for unused in ["NetBSD", "OpenBSD", "DragonFly", "isainfo", "Linux",
                       "python3", "memfd_create", "offset="]:
            self.assertNotIn(unused, bsd)

        self.pack(f"Linux={self.probe}", f"NetBSD={self.probe}")
        mixed = header()
        self.assertIn("uname -p", mixed)
        self.assertIn("memfd_create", mixed)
        self.assertEqual(mixed.count("offset="), 1)
        self.assertNotIn("isainfo", mixed)

        self.bundle = self.root / "split"
        self.pack("--split", f"SunOS={self.probe}")
        split = (self.bundle / "run").read_text()
        self.assertIn("isainfo -n", split)
        for unused in ["uname -p", "BSD", "python3", "SUPERELF_SHM_DIR", "dd bs="]:
            self.assertNotIn(unused, split)

    def test_aligned_extraction(self):
        data = self.probe.read_bytes()
        self.probe.write_bytes(data + bytes(-len(data) % 512))
        self.pack(f"NetBSD={self.probe}")
        header = self.bundle.read_bytes().split(b"\x7fELF", 1)[0]
        self.assertNotIn(b"extra=", header)
        self.assertNotIn(b"$extra", header)
        self.assertNotIn(b"dd bs=1 ", header)
        self.simulate_host("NetBSD", platform.machine())
        self.assertEqual(self.launch().returncode, 37)

    def simulate_host(self, system, machine, processor="", native=""):
        scripts = {
            "uname": """case "$1" in
-s) echo "$TEST_OS" ;;
-m) echo "$TEST_MACHINE" ;;
-p) echo "$TEST_PROCESSOR" ;;
esac""",
            "isainfo": 'test "$1" = -n && echo "$TEST_NATIVE"',
        }
        for name, body in scripts.items():
            command = self.root / name
            command.write_text("#!/bin/sh\n" + body + "\n")
            command.chmod(0o755)
        self.env.update(PATH=str(self.root) + os.pathsep + os.environ["PATH"],
                        TEST_OS=system, TEST_MACHINE=machine,
                        TEST_PROCESSOR=processor, TEST_NATIVE=native)

    @unittest.skipUnless(platform.machine() == "x86_64", "uses x86 aliases")
    def test_mixed_systems(self):
        # Distinct Linux probes let us verify which entry was actually run.
        hosts = [
            ("Linux", "x86_64"),
            ("FreeBSD", "amd64", "amd64"),
            ("NetBSD", "board", "x86_64"),
            ("OpenBSD", "amd64", "unknown"),
            ("DragonFly", "x86_64"),
            ("SunOS", "i86pc", "", "amd64"),
        ]
        inputs = []
        for system, *_ in hosts:
            path = self.root / system
            self.compile_probe(path, system)
            inputs.append(f"{system}={path}")
        for split in [False, True]:
            self.bundle = self.root / f"mixed-{split}"
            if split:
                self.pack("--split", *inputs)
                self.bundle = self.bundle / "run"
            else:
                self.pack(*inputs)
            for host in hosts:
                with self.subTest(split=split, host=host):
                    self.simulate_host(*host)
                    result = self.launch("ok")
                    self.assertEqual(result.returncode, 37, result.stderr)
                    self.assertEqual(result.stdout, host[0].encode() + b"<ok>")
            self.simulate_host("Other", "amd64")
            self.assertEqual(self.launch().returncode, 126)

    def test_osabi(self):
        inputs = []
        for tag, system in [(2, "NetBSD"), (6, "SunOS"), (9, "FreeBSD"), (12, "OpenBSD")]:
            path = self.root / system
            data = bytearray(self.probe.read_bytes())
            data[7] = tag
            path.write_bytes(data)
            inputs.append(path)
        self.pack("--split", *inputs)
        script = (self.bundle / "run").read_text()
        for index, path in enumerate(inputs):
            self.assertIn(f"{path.name}/", script)
            self.assertEqual((self.bundle / f"elf-{index}").read_bytes(), path.read_bytes())

    @unittest.skipUnless(shutil.which("xorriso") and shutil.which("bsdtar"),
                         "requires xorriso and bsdtar")
    def test_hybrid_iso(self):
        inputs = []
        for system in ["FreeBSD", "Linux", "NetBSD"]:
            path = self.root / system
            self.compile_probe(path, system)
            inputs.append(f"{system}={path}")
        self.pack("--iso", *inputs)
        self.assertEqual(self.launch("a").stdout, b"Linux<a>")
        self.simulate_host("FreeBSD", platform.machine())
        self.assertEqual(self.launch("b").stdout, b"FreeBSD<b>")
        image = self.root / "image"
        image.mkdir()
        subprocess.run(["bsdtar", "-xf", self.bundle, "-C", image], check=True)
        for index, system in enumerate(["FreeBSD", "Linux", "NetBSD"]):
            expected = (self.root / system).read_bytes()
            self.assertEqual((image / f"elf-{index}").read_bytes(), expected)
            self.assertEqual(self.bundle.read_bytes().count(expected), 1)
        self.bundle = image / "run"
        for system in ["FreeBSD", "NetBSD"]:
            self.simulate_host(system, platform.machine())
            result = self.launch("a b")
            self.assertEqual(result.returncode, 37, result.stderr)
            self.assertEqual(result.stdout, f"{system}<a b>".encode())

    def test_target_validation(self):
        for label in ["", "Bad|OS", "Bad*", "$(echo)"]:
            self.assertNotEqual(self.pack(f"{label}={self.probe}", check=False).returncode, 0)
        duplicate = self.pack("--os", "FreeBSD", self.probe, f"FreeBSD={self.probe}", check=False)
        self.assertIn(b"duplicate target", duplicate.stderr)

    def test_short_read(self):
        self.pack(self.probe)
        with self.bundle.open("r+b") as stream:
            stream.truncate(self.bundle.stat().st_size - 512)
        result = self.launch()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"truncated", result.stderr)

    @unittest.skipUnless(shutil.which("bwrap"), "requires bubblewrap")
    def test_read_only(self):
        sandbox = ["bwrap", "--ro-bind", "/", "/"]
        check = subprocess.run([*sandbox, "true"], capture_output=True)
        if check.returncode:
            self.skipTest(check.stderr.decode())
        self.env.update(HOME=str(self.root), SUPERELF_SHM_DIR=str(self.root / "missing"))
        check = subprocess.run([*sandbox, "touch", self.root / "forbidden"],
                               capture_output=True)
        self.assertNotEqual(check.returncode, 0)
        self.pack(self.probe)
        self.bundle = self.root / "portable"
        self.pack("--split", self.probe)
        for app in [self.root / "fat program", self.bundle / "run"]:
            with self.subTest(app=app):
                self.bundle = app
                result = self.launch("read only", shell=sandbox)
                self.assertEqual(result.returncode, 37, result.stderr)
                self.assertEqual(result.stdout, b"<read only>")
        self.bundle = self.root / "bsd"
        self.pack("--os", "FreeBSD", self.probe)
        self.simulate_host("FreeBSD", platform.machine())
        self.env.update(SUPERELF_SHM_DIR=str(self.tmp), TMPDIR=str(self.root))
        result = self.launch(shell=sandbox)
        self.assertEqual(result.returncode, 126)
        self.assertIn(b"no usable storage", result.stderr)

    @unittest.skipUnless(platform.machine() == "x86_64", "requires x86 GNU binutils")
    def test_two_architectures(self):
        obj = self.root / "exit.o"
        tiny = self.root / "exit32"
        subprocess.run(["as", "--32", "-o", obj], check=True,
                       input=b".global _start\n_start: mov $1,%eax; mov $32,%ebx; int $0x80\n")
        subprocess.run(["ld", "-N", "-s", "-m", "elf_i386", obj, "-o", tiny],
                       check=True, capture_output=True)
        self.pack(tiny)
        self.assertEqual(self.launch().returncode, 126)
        if tiny.stat().st_size < 512:
            header = self.bundle.read_bytes().split(b"\x7fELF", 1)[0]
            self.assertIn(b"count=1 |", header)
            self.assertNotIn(b"blocks=", header)
        for index, inputs in enumerate([(tiny, self.probe), (self.probe, tiny)]):
            for split in [False, True]:
                self.bundle = self.root / f"bundle-{index}-{split}"
                if split:
                    self.pack("--split", *inputs)
                    self.bundle = self.bundle / "run"
                else:
                    self.pack(*inputs)
                self.assertEqual(self.launch().returncode, 37)
                if os.environ.get("TEST_LINUX32"):
                    result = self.launch(shell=["linux32"])
                    self.assertEqual(result.returncode, 32, result.stderr)

    @unittest.skipUnless(Path("/proc/self/exe").exists(), "requires procfs")
    def test_exact_bytes(self):
        cat = self.root / "cat"
        data = Path("/bin/cat").read_bytes()
        for extra in [0, 1, 511]:
            raw = data + bytes(-len(data) % 512) + b"X" * extra
            cat.write_bytes(raw)
            self.pack(cat)
            result = self.launch("/proc/self/exe")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(result.stdout == raw)
