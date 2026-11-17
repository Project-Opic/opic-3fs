variable("TAG" { default = "oe-1aabc71" })
variable("PREFIX" { default = "registry.opic-dev.ccoe.vip:18700/opic/3fs" })
variable("BUILDER_IMG" { default = "3fs-builder-oe:local" })
variable("SRC" { default = "/opt/3fs-build/3fs-upstream" })

group "default" {
  targets = ["3fs-meta", "3fs-storage", "3fs-mgmtd", "3fs-admin-cli", "3fs-fuse", "3fs-init"]
}

target "_common" {
  context = "."
  contexts = {
    bin = "${SRC}/build/bin"
    data_placement = "${SRC}/deploy/data_placement"
    builder = "${BUILDER_IMG}"
  }
}

target "3fs-components" {
  inherits = ["_common"]
  name = "3fs-${component}"
  matrix = {
    component = ["meta", "storage", "mgmtd", "admin-cli", "fuse"]
  }
  target = "${component}"
  tags = ["${PREFIX}-${component}:${TAG}"]
}

target "3fs-init" {
  inherits = ["_common"]
  target = "init"
  tags = ["${PREFIX}-init:${TAG}"]
}
