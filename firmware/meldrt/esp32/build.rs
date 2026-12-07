fn main() {
    println!("cargo:rerun-if-env-changed=MELDRT_VISION_DIR");
    let vision = std::env::var("MELDRT_VISION_DIR").expect("build the matched C workload first");
    println!("cargo:rerun-if-changed={vision}/libvision.a");
    println!("cargo:rustc-link-search=native={vision}");
    println!("cargo:rustc-link-lib=static=vision");
    println!("cargo:rustc-link-arg=-Tlinkall.x");
}
