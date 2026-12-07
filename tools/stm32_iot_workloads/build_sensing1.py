"""Build the B-L475E-IOT01A SENSING1 CubeIDE project with its GNU toolchain."""

import argparse
import concurrent.futures
import hashlib
from pathlib import Path
import re
import subprocess
import xml.etree.ElementTree as ET


def run(argv):
    subprocess.check_call([str(arg) for arg in argv])


def list_values(tool, name):
    option = next(o for o in tool.findall("option") if o.get("superClass", "").endswith("." + name))
    return [e.get("value").strip('"') for e in option.findall("listOptionValue")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pack", type=Path, help="FP-AI-SENSING1 4.0.3 source root")
    parser.add_argument("output", type=Path)
    parser.add_argument("--io-probes", action="store_true", help="include the optional sampling and UART pressure tasks")
    parser.add_argument("--model-trace", action="store_true", help="observe native task transitions and model windows")
    parser.add_argument("--swd-control", action="store_true", help="select the real sensor workload through SWD")
    args = parser.parse_args()
    if args.swd_control:
        args.model_trace = True
    app = args.pack.resolve() / "Projects/B-L475E-IOT01A/Applications/SENSING1"
    project = app / "STM32CubeIDE/B-L475E-IOT01A"
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    cfg = ET.parse(str(project / ".cproject")).find(".//cconfiguration")
    tools = {t.get("superClass", "").rsplit(".tool.", 1)[-1]: t for t in cfg.iter("tool")}
    cc = tools["c.compiler"]
    ld = tools["c.linker"]
    target = ["-mcpu=cortex-m4", "-mthumb", "-mfpu=fpv4-sp-d16", "-mfloat-abi=hard"]
    cflags = target + ["-std=c99", "-O2", "-g3", "-ffunction-sections", "-fstack-usage", "--specs=nano.specs"]
    cflags.extend("-D" + definition for definition in list_values(cc, "definedsymbols"))
    for path in list_values(cc, "includepaths"):
        cflags.extend(["-I", path.replace("${ProjDirPath}", str(project))])

    entries = cfg.findall(".//sourceEntries/entry")
    roots = {e.get("name") for e in entries}
    excluded = {e.get("name") + "/" + p for e in entries for p in e.get("excluding", "").split("|") if p}
    sources = []
    for item in ET.parse(str(project / ".project")).findall(".//linkedResources/link"):
        name = Path(item.findtext("name"))
        if name.parts[0] not in roots or str(name) in excluded or name.suffix.lower() not in (".c", ".s"):
            continue
        match = re.fullmatch(r"PARENT-(\d+)-PROJECT_LOC/(.+)", item.findtext("locationURI"))
        if not match:
            raise ValueError("Unknown CubeIDE source location for " + str(name))
        source = project.parents[int(match.group(1)) - 1] / match.group(2)
        obj = output / "objects" / name.with_suffix(".o")
        sources.append((source, obj))

    probe_dir = Path(__file__).resolve().parent
    linker_script = project / "LinkerScript.ld"
    if args.io_probes or args.model_trace:
        cflags.extend(["-include", probe_dir / "io_hooks.h"])
    if args.io_probes:
        sources.append((probe_dir / "io_probe.c", output / "objects/io_probe.o"))
        cflags.append("-DENABLE_IO_PROBE")
    if args.model_trace:
        from model_overlay import instrument
        overlay = output / "instrumented-source"
        sources = [(instrument(src, overlay) if src.parent == app / "Src" else src, obj)
                   for src, obj in sources]
        linker_script = instrument(linker_script, overlay)
        sources.append((probe_dir / "model_trace.c", output / "objects/model_trace.o"))
        cflags.append("-DENABLE_MODEL_TRACE")
        if args.swd_control:
            cflags.append("-DENABLE_SWD_CONTROL")

    def compile_one(pair):
        source, obj = pair
        obj.parent.mkdir(parents=True, exist_ok=True)
        flags = cflags if source.suffix.lower() == ".c" else target + ["-x", "assembler-with-cpp", "-g3"]
        run(["arm-none-eabi-gcc"] + flags + ["-c", source, "-o", obj])

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(compile_one, sources))

    elf = output / "SENSING1.elf"
    image = output / "SENSING1.bin"
    combined = output / "SENSING1_BL.bin"
    flags = target + ["--specs=nano.specs", "--specs=nosys.specs", "-u", "_printf_float",
                      "-T", linker_script, "-Wl,--gc-sections,-Map=" + str(output / "SENSING1.map")]
    if args.io_probes:
        flags.append("-Wl,--wrap=RegisterCLICommands")
    if args.model_trace:
        flags.append("-Wl,--wrap=aiRun")
    flags.extend("-L" + str((project / "Debug" / d).resolve()) for d in list_values(ld, "directories"))
    libs = ["-l" + lib for lib in list_values(ld, "libraries")]
    run(["arm-none-eabi-gcc"] + flags + [obj for _, obj in sources] +
        ["-Wl,--start-group"] + libs + ["-lm", "-lc", "-Wl,--end-group", "-o", elf])
    run(["arm-none-eabi-objcopy", "-O", "binary", elf, image])
    stock_app = (app / "Binary/SENSING1.bin").read_bytes()
    stock_combined = (app / "Binary/SENSING1_BL.bin").read_bytes()
    offset = 0x4000
    if stock_combined[offset:] != stock_app:
        raise ValueError("Vendor bootloader/application pair does not match the documented layout")
    linked = subprocess.check_output(["arm-none-eabi-objdump", "-h", str(elf)]).decode()
    if not re.search(r"\.isr_vector\s+\w+\s+08004000\s+08004000", linked):
        raise ValueError("Unexpected application vector address")
    if args.model_trace and not re.search(r"\.mt_buffer\s+00007530\s+10000000", linked):
        raise ValueError("Trace buffer missing from SRAM2")
    combined.write_bytes(stock_combined[:offset] + image.read_bytes())
    run(["arm-none-eabi-size", elf])
    with (output / "SHA256SUMS").open("w") as sums:
        for artifact in (elf, image, combined):
            sums.write(hashlib.sha256(artifact.read_bytes()).hexdigest() + "  " + artifact.name + "\n")
    print("Built {} source files".format(len(sources)))


if __name__ == "__main__":
    main()
