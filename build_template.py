"""Build an unsigned, public Three Houses host from a local nxnative Metal 3 checkout."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile


TITLE_ID = "010055D009F78000"
VERSION = "1.2.0"
UPDATE = "v327680"
PAGE = 16384
LAYOUT = Path(__file__).with_name("section-sizes.json")


def run(args, *, env=None, cwd=None, capture=False):
    result = subprocess.run(list(map(str, args)), cwd=cwd, env=env, check=True,
                            stdout=subprocess.PIPE if capture else None, text=True)
    return result.stdout.strip() if capture else None


def source_snapshot(source, root, patch, revision="HEAD"):
    git = ["git", "-c", f"safe.directory={source.as_posix()}", "-C", source]
    commit = run([*git, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}"], capture=True)
    if revision == "HEAD" and run([*git, "status", "--porcelain", "--untracked-files=no"], capture=True):
        raise ValueError("Source has tracked edits. Supply a clean checkout and its intended --patch, or commit the public source changes first.")
    repo = root / "source"
    repo.mkdir()
    archive = root / "source.tar"
    run([*git, "archive", "--format=tar", f"--output={archive}", commit])
    with tarfile.open(archive) as tar:
        tar.extractall(repo, filter="data")
    if patch:
        git_apply = ["git", "-c", "core.autocrlf=false"]
        if os.name == "nt":
            git_apply.extend(["-c", "core.filemode=false"])
        run([*git_apply, "apply", "--whitespace=nowarn", patch], cwd=repo)
    return repo, commit


def prepare(repo, root, bundle_id):
    ios = repo / "dm" / "ios"
    games = repo / "dm" / "games"
    project = root / "project"
    gen = project / "Gen"
    tables = gen / "dm"
    patched = root / "zero-modules"
    tables.mkdir(parents=True)
    patched.mkdir()
    profile = (games / TITLE_ID / "game.tsv").read_text(encoding="utf-8")
    builds = [row.split("\t") for row in profile.splitlines() if row.startswith("build\t")]
    build = next((row for row in builds if row[1:3] == [UPDATE, VERSION]), None)
    if not build:
        raise ValueError("The requested build is absent from the source game profile.")
    sizes = json.loads(LAYOUT.read_text(encoding="utf-8"))
    module_names = [field.split("=", 1)[0] for field in build[3:]]
    if list(sizes) != module_names:
        raise ValueError("Source build module order differs from the section layout.")
    sections = []
    for module, (x0, writable, x1) in sizes.items():
        if any(length <= 0 or length % PAGE for length in (x0, writable, x1)):
            raise ValueError(f"Invalid page-aligned section lengths for {module}")
        # The upstream assembler reads these sparse files. Only synthetic layout
        # rows are needed to divide them into the public image's three sections.
        with (patched / f"{module}.patched.bin").open("wb") as stream:
            stream.truncate(x0 + writable + x1)
        (patched / f"{module}.fixups.tsv").write_text(
            f"# TEXT_END\t{x0:#x}\n# PATCH_OFF\t{x0 + writable:#x}\n"
            f"# KEY_PAGE_OFF\t{x0 + writable - PAGE:#x}\n# KEY_PAGE_SIZE\t{PAGE:#x}\n")
        for segment, name, length, protection in (
            ("__TEXT", f"__dm{module}x0", x0, 5),
            (f"__DM{module}W", "__img", writable, 3),
            ("__TEXT", f"__dm{module}x1", x1, 5),
        ):
            sections.append(dict(segment=segment, section=name, length=length,
                                 maxprot=protection, initprot=protection))

    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("DM_", "XLATE_", "MSL_"))}
    env.update(GAME=TITLE_ID, DM_GAME=TITLE_ID, DM_METAL3="1", GFXAPI="nvn",
               SETTINGS_PLATFORM="ios", DM_BUNDLE_ID=bundle_id, DM_DISPLAY_NAME="Fire Emblem: Three Houses",
               DM_APP_VERSION=VERSION, DM_TEAM_ID="", DM_APP_CATEGORY="public.app-category.role-playing-games",
               DM_SHOW_FPS="YES", DM_LANG="zh-Hans", DM_SCHEME_NAME="DmIOS", DM_APPICON="",
               PYTHONDONTWRITEBYTECODE="1")
    py = [sys.executable, "-B"]
    embed = gen / "embed.S"
    flags = run([*py, ios / "tools/gen_embed.py", patched, embed, *module_names], env=env, capture=True)
    asm = embed.read_text()
    if os.name == "nt":
        # The upstream generator emits native paths; LLVM assembly string literals interpret backslashes.
        for module in module_names:
            path = patched / f"{module}.patched.bin"
            asm = asm.replace(f'"{path}"', f'"{path.as_posix()}"')
        embed.write_text(asm)
    expected_flags = [f"-Wl,-segprot,__DM{module}W,rw,rw" for module in module_names]
    if flags.split() != expected_flags or any(
            f".section {s['segment']},{s['section']}" not in asm for s in sections):
        raise ValueError("The upstream embed generator emitted a different layout.")
    run([*py, games / "settings.py", TITLE_ID, patched, root / "no-control-file", tables / "launcher.json"],
        env=env, capture=True)
    assets = gen / "Assets.xcassets"
    assets.mkdir()
    (assets / "Contents.json").write_text(json.dumps({"info": {"author": "xcode", "version": 1}}))
    chain_tool = [*py, repo / "dm/gfx/tools/dmsh_chain.py"]
    chain = run(chain_tool, env=env, capture=True)
    header = (repo / "dm/gfx/nvn/dmsh_chain.h").read_text()
    if not re.fullmatch(r"[0-9a-f]{12}", chain) or f'#define DMSH_CHAIN "{chain}"' not in header:
        raise ValueError("Shader translation sources and compiled host chain header disagree.")
    inputs = run([*chain_tool, "--inputs"], env=env, capture=True)
    if not re.fullmatch(r"[0-9a-f]{12}", inputs):
        raise ValueError("Invalid game input digest.")
    adapter = repo / "dm/gfx/nvn/nvn_metal3_compat.inc"
    if not adapter.is_file() or "DM_METAL3=1" not in (ios / "project-metal3.yml").read_text():
        raise ValueError("Source lacks the Metal 3 adapter or its iOS build settings.")
    note = dict(title_id=TITLE_ID, version=VERSION, update=UPDATE, profile=f"dm/games/{TITLE_ID}",
                bundle_id=bundle_id, executable="DmIOS", shader_chain=chain, game_inputs=inputs,
                sections=sections, metal3_adapter_sha256=hashlib.sha256(adapter.read_bytes()).hexdigest())
    return project, env, flags, note


def link(repo, project, env, flags):
    ios = repo / "dm/ios"
    gen = project / "Gen"
    for name in ("Sources", "tools"):
        (project / name).symlink_to(ios / name, target_is_directory=True)
    for spec in ("project.yml", "project-metal3.yml"):
        shutil.copyfile(ios / spec, project / spec)
    config = run([sys.executable, "-B", ios / "tools/gen_build.py", repo / "dm/host", gen],
                 env=env, cwd=project, capture=True)
    (gen / "dm.xcconfig").write_text(
        config + f"\nOTHER_LDFLAGS = $(inherited) $(DM_FRAMEWORKS) {flags} -Wl,-no_adhoc_codesign\n")
    run(["xcodegen", "generate", "--spec", "project-metal3.yml"], cwd=project, env=env)
    derived = project.parent / "derived"
    run(["xcodebuild", "-project", "DmIOS.xcodeproj", "-scheme", "DmIOS", "-configuration", "Release",
         "-destination", "generic/platform=iOS", "-derivedDataPath", derived,
         f"DM_XCODE_OUTPUT_ROOT={derived}", "CODE_SIGNING_ALLOWED=NO", "CODE_SIGNING_REQUIRED=NO",
         "CODE_SIGN_IDENTITY=", "DM_COPY_GAME_RESOURCES=NO", "build"], cwd=project, env=env)
    return derived / "Build/Products/Release-iphoneos/DmIOS.app"


def verify_app(app, note):
    info = plistlib.loads((app / "Info.plist").read_bytes())
    if (info["CFBundleExecutable"], info["CFBundleIdentifier"], info["MinimumOSVersion"]) != (
            "DmIOS", note["bundle_id"], "18.0") or 2 not in info["UIDeviceFamily"]:
        raise ValueError("Linked bundle identity, deployment target or device family differs.")
    if (app / "_CodeSignature").exists() or (app / "embedded.mobileprovision").exists():
        raise ValueError("Expected unsigned output before local packaging and development signing.")
    data = (app / "DmIOS").read_bytes()
    magic, cpu, _, kind, count, cmds_size = struct.unpack_from("<6I", data)
    if (magic, cpu, kind) != (0xFEEDFACF, 0x0100000C, 2):
        raise ValueError("Expected a thin ARM64 executable.")
    pos = 32
    expected = {(s["segment"], s["section"]): s for s in note["sections"]}
    seen = {}
    ios18 = False
    adapter_class = False
    for _ in range(count):
        cmd, size = struct.unpack_from("<II", data, pos)
        if size < 8 or pos + size > 32 + cmds_size:
            raise ValueError("Invalid Mach-O load commands.")
        if cmd == 0x32:  # LC_BUILD_VERSION
            ios18 = struct.unpack_from("<II", data, pos + 8) == (2, 18 << 16)
        if cmd == 0x1D and struct.unpack_from("<I", data, pos + 12)[0]:  # LC_CODE_SIGNATURE
            raise ValueError("The template executable already carries a code signature.")
        if cmd == 0x19:  # LC_SEGMENT_64
            segment_name = data[pos + 8:pos + 24].rstrip(b"\0").decode()
            vm_start, vm_size, file_start, file_size = struct.unpack_from("<4Q", data, pos + 24)
            maxprot, initprot, num = struct.unpack_from("<iiI", data, pos + 56)
            if 72 + 80 * num > size:
                raise ValueError("Truncated Mach-O section list.")
            for index in range(num):
                sect, seg, addr, length, offset, align = struct.unpack_from(
                    "<16s16sQQII", data, pos + 72 + index * 80)
                key = (seg.rstrip(b"\0").decode(), sect.rstrip(b"\0").decode())
                if key == ("__TEXT", "__objc_classname"):
                    adapter_class = b"NX3CommandBuffer\0" in data[offset:offset + length]
                if key in expected:
                    section = expected[key]
                    if (key in seen or (length, maxprot, initprot) != (
                            section["length"], section["maxprot"], section["initprot"])
                            or addr % PAGE or offset % PAGE or align < 14 or offset < 32 + cmds_size
                            or key[0] != segment_name or not (file_start <= offset <= file_start + file_size - length)
                            or not (vm_start <= addr <= vm_start + vm_size - length)
                            or addr - vm_start != offset - file_start
                            or offset + length > len(data) or data.count(b"\0", offset, offset + length) != length):
                        raise ValueError(f"Invalid extent, protection or nonzero bytes in {key}")
                    seen[key] = (offset, offset + length)
        pos += size
    ranges = sorted(seen.values())
    if any(end > start for (_, end), (start, _) in zip(ranges, ranges[1:])):
        raise ValueError("Guest placeholder sections overlap.")
    if pos != 32 + cmds_size or not ios18 or not adapter_class or seen.keys() != expected.keys():
        raise ValueError("Missing iOS 18 target, linked Metal 3 adapter class, or placeholder sections.")
    note.update(executable_sha256=hashlib.sha256(data).hexdigest(), deployment_target="18.0",
                metal_backend="Metal3", verified_zero_sections=len(seen))


def native_tests(repo, root, env, note):
    tests = repo / "dm/gfx/nvn/tests"
    residency = tests / "t_m3_residency_fence.m"
    # The older recording sinks exercise the V5 encoder and do not emulate
    # a device with fences. The V6 test below covers both arms explicitly.
    legacy_env = dict(env, DM_METAL3_RESIDENCY_FENCE="0") if residency.is_file() else env
    compiler = ["xcrun", "--sdk", "macosx", "clang", "-fobjc-arc", "-framework", "Foundation",
                "-framework", "Metal", "-framework", "QuartzCore", "-I", repo]
    groups = tests / "t_m3_read_pipeline_groups.m"
    if groups.is_file():
        probe = root / "test-read-pipeline-groups"
        run([*compiler, groups, "-o", probe], cwd=repo, env=env)
        run([probe], cwd=repo, env=legacy_env)
        note["read_pipeline_groups_test"] = "passed"

    profile = tests / "t_m3_deferred_profile.m"
    if profile.is_file():
        probe = root / "test-deferred-profile"
        run([*compiler, profile, "-o", probe], cwd=repo, env=env)
        run([probe, "0"], cwd=repo, env=legacy_env)
        run([probe, "1"], cwd=repo, env=legacy_env)
        note["pass_profile_test"] = {"direct": "passed", "deferred": "passed"}

    fragment = tests / "t_m3_fragment_trial.m"
    if fragment.is_file():
        probe = root / "test-fragment-trial"
        run([*compiler, fragment, "-o", probe], cwd=repo, env=env)
        run([probe], cwd=repo, env=legacy_env)
        note["fragment_trial_test"] = "passed"

    if residency.is_file():
        probe = root / "test-residency-fence"
        run([*compiler, residency, "-o", probe], cwd=repo, env=env)
        modes = ("default", "0", "1", "ab")
        for encoder_thread in ("0", "1"):
            for mode in modes:
                run([probe, encoder_thread, mode], cwd=repo, env=env)
        note["residency_fence_test"] = {"modes": list(modes), "direct": "passed", "deferred": "passed"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="local public-source Git checkout")
    parser.add_argument("--revision", default="HEAD", help="public commit or ref to export (default: clean HEAD)")
    parser.add_argument("--patch", type=Path, help="optional public Metal 3 adaptation applied to the temporary snapshot")
    parser.add_argument("--bundle-id", default=f"org.nxnative.{TITLE_ID.lower()}")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="verify source, profile, layout and settings on any OS")
    mode.add_argument("--output", type=Path, help="new directory for DmIOS.app and template.json (requires macOS)")
    args = parser.parse_args()
    if args.output and (sys.platform != "darwin" or args.output.exists()):
        parser.error("Building needs macOS and a new output directory.")
    if not re.fullmatch(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", args.bundle_id):
        parser.error("Invalid bundle identifier.")
    patch = args.patch.resolve() if args.patch else None
    with tempfile.TemporaryDirectory(prefix="three-houses-host-") as scratch:
        root = Path(scratch).resolve()
        repo, commit = source_snapshot(args.source.resolve(), root, patch, args.revision)
        project, env, flags, note = prepare(repo, root, args.bundle_id)
        note["source_commit"] = commit
        if patch:
            note["source_patch_sha256"] = hashlib.sha256(patch.read_bytes()).hexdigest()
        if args.check:
            print(json.dumps(note, indent=2))
            return
        native_tests(repo, root, env, note)
        app = link(repo, project, env, flags)
        verify_app(app, note)
        output = args.output.resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent, prefix=".template-") as temp_output:
            delivery = Path(temp_output) / "result"
            shutil.copytree(app, delivery / "DmIOS.app", symlinks=True)
            (delivery / "template.json").write_text(json.dumps(note, indent=2) + "\n", encoding="utf-8")
            if output.exists():
                raise FileExistsError(output)
            delivery.rename(output)
        print(output)


if __name__ == "__main__":
    main()
