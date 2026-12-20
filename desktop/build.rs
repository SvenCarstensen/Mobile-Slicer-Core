fn main() {
    #[cfg(windows)]
    {
        println!("cargo:rerun-if-changed=../packaging/windows.manifest");
        let mut resource = winresource::WindowsResource::new();
        resource
            .set("FileDescription", "Mobile Slicer Helper")
            .set("ProductName", "Mobile Slicer Helper")
            .set_manifest_file("../packaging/windows.manifest");
        println!("cargo:rerun-if-env-changed=MOBILE_SLICER_WIN_ICON");
        if let Ok(path) = std::env::var("MOBILE_SLICER_WIN_ICON") {
            println!("cargo:rerun-if-changed={path}");
            resource.set_icon(&path);
        }
        resource
            .compile()
            .expect("Could not embed the Windows resources");
    }
}
