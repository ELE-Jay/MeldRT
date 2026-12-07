"""Prepare two recorded-input replay intervals on leon from the pinned ST SENSING1 package."""
import argparse
import ctypes
import hashlib
import json
import re
import struct
import subprocess
import wave
from pathlib import Path
from statistics import median

import numpy as np


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fnv(data):
    h = 2166136261
    for v in data:
        h = ((h ^ v) * 16777619) & 0xffffffff
    return h


def c_array(source, name, dtype):
    match = re.search(r'\b' + name + r'\s*\[[^]]+\]\s*=\s*\{([^}]+)\}', source, re.S)
    if not match:
        raise ValueError("Missing vendor table " + name)
    entries = [v.strip().rstrip("fFuU") for v in match.group(1).split(",") if v.strip()]
    return np.array(entries, dtype=dtype)


def motion_features(app, out):
    test = (app / "Src/har_ProcessingTest.c").read_text(encoding="latin-1")
    # These are the upstream WSDM test sequences, converted into HAR_IGN input units.
    original = np.vstack([c_array(test, name + "_buffer", np.float32).reshape(300, 3)
                          for name in ("standing", "walking")])
    factors = (app / "Inc/TargetFeatures.h").read_text()
    factor = float(re.search(r'#define FROM_G_TO_MS_2\s+\(([\d.]+)F\)', factors).group(1))
    times = np.arange(1, 680) * .038
    axes = np.stack([np.interp(times, np.arange(len(original)) * .05, dim) for dim in original.T], axis=1) / factor
    # Use the upstream gravity filter with its original static state. The shim only supplies types.
    header = out / "har-host-types.h"
    header.write_text("#include <math.h>\n#include <stdint.h>\n"
                      "typedef struct {float AccX, AccY, AccZ;} HAR_input_t;\n")
    libpath = out / "har-host.so"
    subprocess.check_call(["cc", "-std=c99", "-O2", "-fPIC", "-shared", "-D__PREPROCESSING_H__",
                           "-I", str(app / "Inc"), "-include", str(header), str(app / "Src/har_Preprocessing.c"),
                           "-lm", "-o", str(libpath)])
    class Axes(ctypes.Structure):
        _fields_ = [(n, ctypes.c_float) for n in ("x", "y", "z")]
    lib = ctypes.CDLL(str(libpath))
    transform = lib.gravity_suppress_rotate
    transform.argtypes, transform.restype = [ctypes.POINTER(Axes)], Axes
    values = []
    for xyz in axes:
        result = transform(ctypes.byref(Axes(*xyz)))
        values.append([result.x, result.y, result.z])
    values = np.array(values, dtype="<f4")
    if not np.isfinite(values).all():
        raise ValueError("Non-finite upstream motion preprocessing output")
    return values


def acoustic_features(pack, app):
    audio = pack / "Middlewares/ST/STM32_AI_AudioPreprocessing_Library"
    with wave.open(str(audio / "Python/bus.wav"), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
            raise ValueError("Expected mono PCM16 at 16 kHz")
        pcm = np.frombuffer(wav.readframes(wav.getnframes()), dtype="<i2").astype(np.float32) / 32768
    tables = (audio / "Src/common_tables.c").read_text()
    hann = c_array(tables, "hannWin_1024", np.float32)
    starts = c_array(tables, "melFiltersStartIndices_1024_30", int)
    stops = c_array(tables, "melFiltersStopIndices_1024_30", int)
    coefs = c_array(tables, "melFilterLut_1024_30", np.float32)
    filters = np.zeros((30,513), dtype=np.float32)
    off = 0
    for filt, left, right in zip(filters, starts, stops):
        length = right - left + 1
        filt[left:right+1] = coefs[off:off+length]
        off += length
    assert off == len(coefs)
    scaler = (app / "Src/asc_featurescaler.c").read_text()
    mean, std = [c_array(scaler, "featureScaler" + x, np.float32) for x in ("Mean", "Std")]
    network = (app / "Src/asc.c").read_text()
    quant = network.split("ai_intq_info_list input_0_output_intq =",1)[1].split(";",1)[0]
    scale = float(re.search(r'AI_PACK_INTQ_SCALE\(([\d.eE+-]+)f\)',quant).group(1))
    zero = int(re.search(r'AI_PACK_INTQ_ZP\((-?\d+)\)',quant).group(1))
    def window(index):
        columns = []
        for col in range(32):
            offset = (32*(index-1)+col)*512
            frame = pcm[offset:offset+1024]
            spectrum = np.fft.rfft(frame * hann)
            power = (spectrum.real**2 + spectrum.imag**2).astype(np.float32)
            columns.append(filters.dot(power))
        spec = np.stack(columns,axis=1).ravel()
        normalized = np.maximum(spec / spec.max(), np.float32(1e-8))
        z = (10*np.log10(normalized) - mean) / std
        scaled = np.float32(zero) + z * np.float32(1./scale)
        signed = np.copysign(np.floor(np.abs(scaled)+.5), scaled)
        return signed.clip(-128,127).astype(np.int8).tobytes()
    return window, scale, zero


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("base",type=Path); p.add_argument("out",type=Path)
    args = p.parse_args()
    b, out = args.base.resolve(), args.out.resolve()
    out.mkdir(parents=True,exist_ok=True)
    pack = b / "vendor/pack-verified"
    app = pack / "Projects/B-L475E-IOT01A/Applications/SENSING1"
    audio = pack / "Middlewares/ST/STM32_AI_AudioPreprocessing_Library"
    motion = motion_features(app,out)
    acoustic, scale, zero = acoustic_features(pack,app)
    # Cold audio stream: first 1024 samples, then 31 hops of 512; subsequent windows every 1024 ms.
    # These intervals contain the first simultaneous release and the first HAR release inside
    # a preceding ASC call, based on nominal periods and prior isolated service observations.
    segments = []
    patterns = []
    tensors = bytearray()
    training = {}
    records = []
    for model in ("har","asc"):
        paths = sorted((b/"runs/f4-models-v2").glob("r[123]-"+model+"-0/verified.json"))
        assert len(paths)==3
        records.extend(paths)
        training[model] = int(median(json.loads(f.read_text())["models"][model]["call_wall"]["p50"] for f in paths))
    sources = [app/"Src/har_ProcessingTest.c",app/"Src/har_Preprocessing.c",app/"Inc/SENSING1.h",
               app/"Inc/TargetFeatures.h",app/"Src/asc.c",app/"Src/asc_featurescaler.c",app/"Src/main.c",
               app/"Src/asc_processing.c", app/"Src/ai_common.c",audio/"Python/bus.wav",audio/"Src/common_tables.c",
               audio/"Src/feature_extraction.c",audio/"Src/mel_filterbank.c"]
    for origin, focus in ((15500000,16416000),(23800000,24608000)):
        events = []
        for k in range(1,35):
            for name, time in (("asc",32000+k*1024000),("har",k*912000)):
                if origin < time <= origin+2000000:
                    source = acoustic(k) if name=="asc" else motion[(k-1)*24:k*24].tobytes()
                    assert len(source)==(960 if name=="asc" else 288)
                    events.append({"model":name,"source_id":k,"due_us":time-origin,"source_end_us":time,
                                   "offset":len(tensors),"fnv":fnv(source),"sha256":hashlib.sha256(source).hexdigest()})
                    tensors.extend(source)
        events.sort(key=lambda e:(e["due_us"],e["model"]))
        segments.append({"origin_us":origin,"horizon_us":2000000,"focus_us":focus-origin,"jobs":events})
        patterns.append("{" + ",".join("{%du,%du,%du,%du,%uu}" % (e["due_us"],1 if e["model"]=="har" else 2,
                             e["source_id"],e["offset"],e["fnv"]) for e in events) + "}")
    binary = out/"recorded-inputs.bin"
    binary.write_bytes(tensors)
    meta={"segments":segments, "history_us":training, "asc_input_scale":scale,"asc_input_zero_point":zero,
          "sources":{str(f.relative_to(b)):sha(f) for f in sources+records},
          "input_sha256":sha(binary),"front_end":"offline features; 15 s standing then 15 s walking from ST WSDM test vectors at 20 Hz interpolated to 38 ms, converted to g; official HAR_IGN gravity filter; PCM16, Hann, FFT and pinned Mel tables, log, scaler and int8 quantization",
          "partial_windows_at_origin":"only complete recorded tensors are released in the replay intervals"}
    (out/"recorded-inputs.json").write_text(json.dumps(meta,indent=2)+"\n")
    (out/"window_inputs.h").write_text(
        "static const struct window_desc jobs[2][5]={"+",\n".join(patterns)+"};\n"
        "static const unsigned job_count[2]={%d,%d};\n"%tuple(len(s["jobs"]) for s in segments)+
        "static const unsigned focus_at[2]={%d,%d};\n"%tuple(s["focus_us"] for s in segments)+
        "#define HAR_HISTORY_US %du\n#define ASC_HISTORY_US %du\n"%(training["har"],training["asc"])+
        "#define RECORDED_ASC_SCALE %.17gf\n#define RECORDED_ASC_ZERO %d\n"%(scale,zero)+
        "static const unsigned char tensor_bytes[] __attribute__((aligned(16)))={\n"+
        ",\n".join(",".join(map(str,tensors[i:i+32])) for i in range(0,len(tensors),32))+"};\n")
    print("Prepared",sum(len(s["jobs"]) for s in segments),"distinct recorded tensors;",training)


if __name__=="__main__":
    main()
