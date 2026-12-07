"""Read the live, initialized ASC input descriptor from an exact ELF before starting the timed workload."""
import argparse
import fcntl
import json
import re
import struct
from pathlib import Path

from acquire import MAGIC, identity, openocd, saved, sha, symbols, tclpath


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("build",type=Path); p.add_argument("reference_run",type=Path); p.add_argument("out",type=Path)
    p.add_argument("--guard",choices=("read","valid","wrong-scale","wrong-zero"),default="read")
    args=p.parse_args()
    b=args.build.resolve(); out=args.out.resolve()
    out.mkdir(parents=True,exist_ok=False)
    names=symbols(b)
    spec=json.loads((b/"recorded-inputs.json").read_text())
    req=names["request"][0]
    address=names["recorded_quantization_matches"][0]
    paths=[(b/"workload.bin",0x20000000),(b/"ccm-init.bin",0x10000000)]
    log=out/"capture.log"
    command="reset halt; proc contents {f} {set h [open $f rb]; set s [read $h]; close $h; return $s}; "
    for src,base in paths:
        readback=out/("loaded-"+src.name)
        command+="load_image {} {} bin; dump_image {} {} {}; ".format(tclpath(src),base,tclpath(readback),base,src.stat().st_size)
        command+="if {{![string equal [contents {}] [contents {}]]}} {{error WRONG_IMAGE}}; ".format(tclpath(src),tclpath(readback))
    for i,val in enumerate((MAGIC,1,11,0,0)):
        command+="mww {} {}; ".format(req+4*i,val)
    command+=("bp {} 2 hw; resume {}; wait_halt 4000; reg pc; dump_image {} 0x10000000 65536; rbp {}; "
              .format(address,names["Reset_Handler"][0],tclpath(out/"initialized-ccm.bin"),address))
    if args.guard!="read":
        if args.guard=="valid":
            command+="bp {} 2 hw; ".format(names["controller"][0])
        else:
            field=0 if args.guard=="wrong-scale" else 4
            command+="mem2array meta 32 {} 1; ".format(names["asc_in"][0]+20)
            command+="mem2array listptr 32 [expr {$meta(0)+4}] 1; mem2array info 32 [expr {$listptr(0)+4}] 1; "
            command+="mem2array field 32 [expr {{$info(0)+{}}}] 1; ".format(field)
            command+=("mww $field(0) 0x3f800000; " if field==0 else "mwb $field(0) 41; ")
        command+="resume; wait_halt 4000; reg pc; dump_image {} {} 84; ".format(tclpath(out/"endpoint.bin"),names["evidence"][0])
        if args.guard=="valid":
            command+="rbp {}; ".format(names["controller"][0])
    command+="reset run"
    with (Path.home()/"esp32-pilot/f407-board.lock").open("a") as lock:
        fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        if identity(out/"identity.log")!=json.loads((args.reference_run/"chip.json").read_text()):
            raise ValueError("Physical target differs from measured board")
        try:
            observed_log=openocd(log,command,work_size=0)
        finally:
            openocd(out/"restoration.log","reset halt; dump_image {} 0x08000000 1048576; reset run".format(
                tclpath(out/"flash-after.bin")),work_size=0)
    if sha(out/"flash-after.bin")!=sha(args.reference_run/"original-flash.bin"):
        raise ValueError("Original flash identity changed")
    raw=(out/"initialized-ccm.bin").read_bytes()
    def get(fmt,ptr):
        if not 0x10000000<=ptr<=0x10010000-struct.calcsize(fmt):
            raise ValueError("Descriptor points outside captured CCM")
        return struct.unpack_from(fmt,raw,ptr-0x10000000)
    buf=names["asc_in"][0]
    batches,height,width=get("<3H",buf+4)
    channels,_,meta=get("<3I",buf+12)
    flags,info_list=get("<2I",meta)
    info_flags,size,info=get("<HHI",info_list)
    ps,pz=get("<2I",info)
    scale,=get("<f",ps)
    zero,=get("<b",pz)
    if not(flags&1 and info_flags&4) or (batches,height,width,channels,size)!=(1,30,32,1,1):
        raise ValueError("Unexpected initialized network input descriptor")
    if (scale,zero)!=(spec["asc_input_scale"],spec["asc_input_zero_point"]):
        raise ValueError("Host quantization differs from on-chip descriptor")
    if args.guard!="read":
        endpoint=struct.unpack("<21I",(out/"endpoint.bin").read_bytes())
        expected_status=0 if args.guard=="valid" else 96
        if endpoint[9]!=expected_status or any(endpoint[11:15]):
            raise ValueError("Unexpected guard verdict or timed workload already started")
        if args.guard=="valid":
            pc=re.findall(r"pc \(/32\):\s*(0x[0-9a-f]+)",observed_log,re.I)
            if not pc or int(pc[-1],16)!=names["controller"][0]:
                raise ValueError("Valid input failed to reach workload controller")
    observed={"elf_sha256":sha(b/"workload.elf"),"original_flash_sha256":sha(out/"flash-after.bin"),
              "on_board_scale":scale,"on_board_zero":zero,"dtype":"int8","shape":[height,width,channels],
              "timed_windows":0,"guard_control":args.guard,
              "endpoint":"pre-workload control","status_before_reset":expected_status if args.guard!="read" else None}
    saved(out/"verified.json",observed)
    print("Initialized on-chip ASC input descriptor matches:",scale,zero,(height,width,channels))


if __name__=="__main__":
    main()
