#!/usr/bin/env python3
"""Integrate KernelSU-Next (manual hooks) into a stock 4.14.x kernel tree.

Usage (from kernel source root):
    python3 ../ksu/integrate_ksun.py /tmp/stock.config

The script is idempotent: running it twice is a no-op.
The KSU-Next source must already be present at ./KernelSU-Next/kernel.
"""

import os
import sys

ROOT = os.getcwd()
CONFIG = sys.argv[1] if len(sys.argv) > 1 else "/tmp/stock.config"

EXEC_EXTERN = """#ifdef CONFIG_KSU
__attribute__((hot))
extern int ksu_handle_execveat(int *fd, struct filename **filename_ptr,
				void *argv, void *envp, int *flags);
#endif

"""

OPEN_EXTERN = """#ifdef CONFIG_KSU
__attribute__((hot))
extern int ksu_handle_faccessat(int *dfd, const char __user **filename_user,
				int *mode, int *flags);
#endif

"""

READ_EXTERN = """#ifdef CONFIG_KSU
extern bool ksu_vfs_read_hook __read_mostly;
extern __attribute__((cold)) int ksu_handle_sys_read(unsigned int fd,
				char __user **buf_ptr, size_t *count_ptr);
#endif

"""

STAT_EXTERN = """#ifdef CONFIG_KSU
__attribute__((hot))
extern int ksu_handle_stat(int *dfd, const char __user **filename_user,
				int *flags);
#endif
"""

REBOOT_EXTERN = """#ifdef CONFIG_KSU
extern int ksu_handle_sys_reboot(int magic1, int magic2, unsigned int cmd, void __user **arg);
#endif
"""

KSU_CONFIG = """
# ---- KernelSU-Next (manual hook mode for non-GKI 4.14) ----
CONFIG_KSU=y
# CONFIG_KSU_DEBUG is not set
# CONFIG_KSU_DISABLE_MANAGER is not set
# CONFIG_KSU_DISABLE_POLICY is not set
# CONFIG_KSU_ALLOWLIST_WORKAROUND is not set
CONFIG_KSU_MANUAL_HOOK=y
# CONFIG_KSU_KPROBES_HOOK is not set
"""

STAT_HOOK = """
#ifdef CONFIG_KSU
	ksu_handle_stat(&dfd, &filename, &flag);
#endif
"""


def read(rel):
    p = os.path.join(ROOT, rel)
    if not os.path.isfile(p):
        raise SystemExit("MISSING FILE: " + rel)
    with open(p, "r", encoding="utf-8", errors="surrogateescape") as f:
        return f.read()


def write(rel, text):
    p = os.path.join(ROOT, rel)
    with open(p, "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
        f.write(text)


def once(text, old, new, label):
    n = text.count(old)
    if n != 1:
        raise SystemExit("ANCHOR '%s': expected 1 match, got %d" % (label, n))
    return text.replace(old, new, 1)


def patch(rel, transform):
    before = read(rel)
    after = transform(before)
    if after == before:
        print("ALREADY PATCHED", rel)
        return
    write(rel, after)
    print("PATCHED", rel)


def check_source():
    kdir = os.path.join(ROOT, "KernelSU-Next", "kernel")
    if not os.path.isdir(kdir) or not os.path.isfile(os.path.join(kdir, "Kbuild")):
        raise SystemExit("KernelSU-Next/kernel source not found at " + kdir)
    link = os.path.join(ROOT, "drivers", "kernelsu")
    if not os.path.lexists(link):
        os.symlink("../KernelSU-Next/kernel", link)
        print("SYMLINK drivers/kernelsu -> ../KernelSU-Next/kernel")


def patch_kconfig(s):
    if 'source "drivers/kernelsu/Kconfig"' in s:
        return s
    return once(
        s,
        'source "drivers/p73-spi/Kconfig"\nendmenu',
        'source "drivers/p73-spi/Kconfig"\nsource "drivers/kernelsu/Kconfig"\nendmenu',
        "drivers/Kconfig endmenu",
    )


def patch_drivers_makefile(s):
    if "obj-$(CONFIG_KSU)" in s:
        return s
    # This OSS branch ships a stray conflict marker at EOF; strip any such markers.
    lines = [l for l in s.splitlines() if not l.startswith(">>>>>>> ")]
    lines.append("")
    lines.append("obj-$(CONFIG_KSU) += kernelsu/")
    return "\n".join(lines) + "\n"


def patch_exec(s):
    if "ksu_handle_execveat" in s:
        return s
    s = once(
        s,
        "int do_execve(struct filename *filename,\n",
        EXEC_EXTERN + "int do_execve(struct filename *filename,\n",
        "exec extern",
    )
    s = once(
        s,
        """	struct user_arg_ptr argv = { .ptr.native = __argv };
	struct user_arg_ptr envp = { .ptr.native = __envp };
	return do_execveat_common(AT_FDCWD, filename, argv, envp, 0);
}""",
        """	struct user_arg_ptr argv = { .ptr.native = __argv };
	struct user_arg_ptr envp = { .ptr.native = __envp };
#ifdef CONFIG_KSU
	ksu_handle_execveat((int *)AT_FDCWD, &filename, &argv, &envp, 0);
#endif
	return do_execveat_common(AT_FDCWD, filename, argv, envp, 0);
}""",
        "do_execve hook",
    )
    s = once(
        s,
        """		.ptr.compat = __envp,
	};
	return do_execveat_common(AT_FDCWD, filename, argv, envp, 0);""",
        """		.ptr.compat = __envp,
	};
#ifdef CONFIG_KSU
	ksu_handle_execveat((int *)AT_FDCWD, &filename, &argv, &envp, 0);
#endif
	return do_execveat_common(AT_FDCWD, filename, argv, envp, 0);""",
        "compat_do_execve hook",
    )
    return s


def patch_open(s):
    if "ksu_handle_faccessat" in s:
        return s
    s = once(s, '#include "internal.h"\n', '#include "internal.h"\n' + OPEN_EXTERN, "open extern")
    return once(
        s,
        """	unsigned int lookup_flags = LOOKUP_FOLLOW;

	if (mode & ~S_IRWXO)""",
        """	unsigned int lookup_flags = LOOKUP_FOLLOW;

#ifdef CONFIG_KSU
	ksu_handle_faccessat(&dfd, &filename, &mode, NULL);
#endif
	if (mode & ~S_IRWXO)""",
        "faccessat hook",
    )


def patch_read(s):
    if "ksu_handle_sys_read" in s:
        return s
    s = once(
        s,
        "SYSCALL_DEFINE3(read, unsigned int, fd, char __user *, buf, size_t, count)\n",
        READ_EXTERN + "SYSCALL_DEFINE3(read, unsigned int, fd, char __user *, buf, size_t, count)\n",
        "read extern",
    )
    return once(
        s,
        """SYSCALL_DEFINE3(read, unsigned int, fd, char __user *, buf, size_t, count)
{
	struct fd f = fdget_pos(fd);
	ssize_t ret = -EBADF;

	if (f.file) {""",
        """SYSCALL_DEFINE3(read, unsigned int, fd, char __user *, buf, size_t, count)
{
	struct fd f = fdget_pos(fd);
	ssize_t ret = -EBADF;

#ifdef CONFIG_KSU
	if (unlikely(ksu_vfs_read_hook))
		ksu_handle_sys_read(fd, &buf, &count);
#endif

	if (f.file) {""",
        "sys_read hook",
    )


def patch_stat(s):
    if "ksu_handle_stat" in s:
        return s
    s = once(
        s,
        "#if !defined(__ARCH_WANT_STAT64) || defined(__ARCH_WANT_SYS_NEWFSTATAT)\n",
        STAT_EXTERN + "#if !defined(__ARCH_WANT_STAT64) || defined(__ARCH_WANT_SYS_NEWFSTATAT)\n",
        "stat extern",
    )
    block = """	struct kstat stat;
	int error;

	error = vfs_fstatat(dfd, filename, &stat, flag);"""
    repl = """	struct kstat stat;
	int error;
""" + STAT_HOOK + """
	error = vfs_fstatat(dfd, filename, &stat, flag);"""
    n = s.count(block)
    if n < 3:
        raise SystemExit("ANCHOR 'fstatat hooks': expected >=3 matches, got %d" % n)
    print("fstatat hooks:", n)
    return s.replace(block, repl)


def patch_reboot(s):
    if "ksu_handle_sys_reboot" in s:
        return s
    s = once(
        s,
        "SYSCALL_DEFINE4(reboot, int, magic1, int, magic2, unsigned int, cmd,\n",
        REBOOT_EXTERN + "SYSCALL_DEFINE4(reboot, int, magic1, int, magic2, unsigned int, cmd,\n",
        "reboot extern",
    )
    return once(
        s,
        """	char buffer[256];
	int ret = 0;

	/* We only trust the superuser with rebooting the system. */""",
        """	char buffer[256];
	int ret = 0;
#ifdef CONFIG_KSU
	ksu_handle_sys_reboot(magic1, magic2, cmd, &arg);
#endif

	/* We only trust the superuser with rebooting the system. */""",
        "sys_reboot hook",
    )


def patch_config():
    with open(CONFIG, "r", encoding="utf-8", errors="surrogateescape") as f:
        s = f.read()
    if "CONFIG_KSU=y" in s:
        print("ALREADY PATCHED config", CONFIG)
        return
    if not s.endswith("\n"):
        s += "\n"
    with open(CONFIG, "w", encoding="utf-8", errors="surrogateescape", newline="\n") as f:
        f.write(s + KSU_CONFIG)
    print("PATCHED config", CONFIG)


def main():
    check_source()
    patch("drivers/Kconfig", patch_kconfig)
    patch("drivers/Makefile", patch_drivers_makefile)
    patch("fs/exec.c", patch_exec)
    patch("fs/open.c", patch_open)
    patch("fs/read_write.c", patch_read)
    patch("fs/stat.c", patch_stat)
    patch("kernel/reboot.c", patch_reboot)
    patch_config()
    print(">>> KernelSU-Next integration done")


if __name__ == "__main__":
    main()
