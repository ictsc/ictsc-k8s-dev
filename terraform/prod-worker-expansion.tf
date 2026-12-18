# These workers are allocated after the existing prod workers and bastion.
# Keep their addresses and resource keys independent of the older count-based
# definitions, which do not describe the current worker-4 through worker-6.
locals {
  prod_expansion_workers = local.env == "prod" ? {
    "ictsc-prod-worker-7" = {
      external_ip = "163.43.86.208"
      internal_ip = "192.168.100.107"
      longhorn_gb = 40
    }
    "ictsc-prod-worker-8" = {
      external_ip = "163.43.86.209"
      internal_ip = "192.168.100.108"
      longhorn_gb = 100
    }
    "ictsc-prod-worker-9" = {
      external_ip = "163.43.86.210"
      internal_ip = "192.168.100.109"
      longhorn_gb = 100
    }
  } : {}
}

resource "sakura_cdrom" "prod_expansion_worker" {
  for_each = local.prod_expansion_workers

  name           = "${each.key}-cidata"
  tags           = ["ictsc", "prod", "talos", "cidata"]
  size           = 5
  iso_image_file = "${path.module}/../talos/build/ictsc-prod/iso/${each.key}.iso"
}

resource "sakura_disk" "prod_expansion_worker_os" {
  for_each = local.prod_expansion_workers

  name              = each.key
  tags              = ["ictsc", "prod", "worker-node"]
  plan              = "ssd"
  connector         = "virtio"
  size              = 40
  source_archive_id = "113802218463"

  lifecycle {
    prevent_destroy = true
    ignore_changes  = [source_archive_id]
  }
}

resource "sakura_disk" "prod_expansion_worker_longhorn" {
  for_each = local.prod_expansion_workers

  name      = "${each.key}-longhorn-${each.value.longhorn_gb}g"
  tags      = ["ictsc", "prod", "worker-node", "longhorn"]
  plan      = "ssd"
  connector = "virtio"
  size      = each.value.longhorn_gb

  lifecycle {
    prevent_destroy = true
  }
}

resource "sakura_server" "prod_expansion_worker" {
  for_each = local.prod_expansion_workers

  name             = each.key
  tags             = ["ictsc", "prod", "worker-node"]
  core             = 6
  memory           = 12
  cdrom_id         = sakura_cdrom.prod_expansion_worker[each.key].id
  interface_driver = "virtio"
  disks = [
    sakura_disk.prod_expansion_worker_os[each.key].id,
    sakura_disk.prod_expansion_worker_longhorn[each.key].id,
  ]

  # Existing prod external switch, worker packet filter, and internal switch.
  network_interface = [
    {
      upstream         = "113802218437"
      user_ip_address  = each.value.external_ip
      packet_filter_id = "113802218460"
    },
    {
      upstream        = "113802218435"
      user_ip_address = each.value.internal_ip
    },
  ]

  lifecycle {
    prevent_destroy = true
  }
}
