# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage the 26C91 software account service in the current build directory."""
import shutil
import subprocess
import tomllib

from board import require
from paths import ROOT, SOURCES_LOCK
from stack import X, ensure_source

REPO = "lenzhang/UniXNU-xiaomipad8pro"
HOOKS = ROOT / "board/gaokun3/package/GaokunKeyStoreHooks.inc"
DRIVER = "NativeKeyStoreEvents.cpp"
# These anchors belong to the pinned Sheng recipe assembled by kernel_board.
OLD_BUILD = """print(run(['python3', ROOT / 'scripts/build-arm-driver.py', 'NativeKeyStoreEvents'], text=True), end='')
keyevents = ROOT / 'build/apple-key-store-state'"""
OLD_SOURCE = "ROOT / 'drivers/AppleKeyStoreState/NativeKeyStoreEvents.cpp',"
# Use a separate object directory and retain the arm64e deployment check.
# Limiting inlining keeps externalMethod within the 4 KiB frame budget.
BUILD = """from kernel_target import check_object
keyevents = OUT / 'piano-compat/AppleKeyStoreState'
aks_obj = keyevents / 'NativeKeyStoreEvents.o'
compile_cpp(keyevents / 'NativeKeyStoreEvents.cpp', aks_obj,
            ['-mgeneral-regs-only', '-Os', '-fno-inline-functions', '-Wframe-larger-than=4096'])
check_object(aks_obj.read_bytes(), 'NativeKeyStoreEvents')"""


def _blob(src, rev, path):
    return subprocess.check_output(["git", "-C", src, "show", f"{rev}:package/{path}"])


def bind_probe(probe):
    """Use Piano's per-user callbacks with the board's existing late initializer."""
    text = probe.read_text()
    begin = "volatile uint32_t native_keyevents_stage"
    end = "static void native_keyevents_probe(void)"
    register = "    IOService *provider = IOService::getResourceService();"
    for anchor in (begin, end, register, "    native_keyevents_static_init();"):
        require(text.count(anchor) == 1, "unexpected key store probe: " + anchor)
    require(text.index(begin) < text.index(end) < text.index(register), "key store probe order")
    # Do not register when the release provider is unavailable.
    text = text.replace(register, "    if (source_corecrypto14_original() == nullptr) return;\n" + register)
    probe.write_text(text[:text.index(begin)] + HOOKS.read_text() + text[text.index(end):])


def stage_keychain(recipe, out):
    import release_apfs as release_os

    if recipe.count(OLD_BUILD) != 1 or recipe.count(OLD_SOURCE) != 1:
        raise ValueError("unexpected AppleKeyStoreState recipe")
    pin = tomllib.loads(SOURCES_LOCK.read_text())["kernel_src"][REPO]
    if pin["url"] != f"https://github.com/{REPO}.git":
        raise ValueError("unexpected system Keychain source")
    rev = pin["commit"]
    ensure_source(REPO, rev)
    src = X / "src" / REPO.split("/")[1]
    staged = out / "piano-compat"
    if staged.exists():
        shutil.rmtree(staged)
    package = staged / "AppleKeyStoreState"
    package.mkdir(parents=True)
    (staged / "include").mkdir()
    # Read only pinned blobs. Untracked files in the checkout must not be compiled.
    files = subprocess.check_output(
        ["git", "-C", src, "ls-tree", "--name-only", rev + ":package/AppleKeyStoreState"],
        text=True,
    ).splitlines()
    for name in files:
        if name.endswith((".cpp", ".h")) or name in ("LICENSE", "UPSTREAM", "NOTICE.full-keys-1227.md"):
            (package / name).write_bytes(_blob(src, rev, "AppleKeyStoreState/" + name))
    header = "include/PianoDriverDefaults.h"
    (staged / header).write_bytes(_blob(src, rev, header))
    driver = package / DRIVER
    driver.write_text(driver.read_text() + '\nextern "C" IOService *native_keyevents_allocate(void) { return new AppleKeyStore; }\n')
    bind_probe(out / "KeyStoreProbe.cpp")
    code = recipe
    recipe = BUILD + '''
piano_obj=keyevents/'PianoKeyStore.o'
compile_cpp(keyevents/'PianoKeyStore.cpp',piano_obj,
            ['-mgeneral-regs-only','-Os','-fno-inline-functions','-Wframe-larger-than=4096'])
check_object(piano_obj.read_bytes(), 'PianoKeyStore')
'''
    recipe += "imports = " + repr(sorted(release_os.PIANO_CC)) + "\n"
    recipe += r'''
def crypto_imports(path):
    return {n for n in run([llvm / 'llvm-nm', '-ju', path], text=True).split() if n.startswith(('_cc', '_gk_core_cc'))}
require(crypto_imports(aks_obj) == set(imports), 'unexpected provider inputs')
require(not crypto_imports(piano_obj), 'unexpected board provider inputs')
aliases = keyevents / 'corecrypto.imports'
aliases.write_text(''.join(f'{n} _gk_core{n}\n' for n in imports))
run([llvm / 'llvm-objcopy', '--redefine-syms='+str(aliases), aks_obj])
require(crypto_imports(aks_obj) == {'_gk_core' + n for n in imports}, 'ambiguous native provider binding')
check_object(aks_obj.read_bytes(), 'NativeKeyStoreEvents')
'''
    objects = "keyevents_late, *input_objects"
    require(code.count(objects) == 1, "changed object list")
    code = code.replace(OLD_BUILD, recipe).replace(
        OLD_SOURCE, "keyevents/'NativeKeyStoreEvents.cpp',keyevents/'PianoKeyStore.cpp',"
    )
    return code.replace(objects, "keyevents_late, piano_obj, *input_objects")
