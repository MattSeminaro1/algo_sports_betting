terraform {
  required_version = ">= 1.5"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 5.0"
    }
  }
  # State is local for now. It contains the ParlayAPI key (see variables.tf),
  # so deploy/terraform/*.tfstate is gitignored. Move it to a GCS backend when
  # more than one machine needs to apply -- see README.md.
}

provider "google" {
  project = var.project_id
  region  = var.region
  zone    = var.zone
}

# The collector reads and writes nothing in GCP -- it talks to ParlayAPI and
# writes to its own disk -- so it gets an account with no project roles at all.
# The default Compute service account would come with Editor, which is a large
# blast radius for a process that only needs outbound HTTPS.
resource "google_service_account" "stream" {
  account_id   = "algo-stream"
  display_name = "ParlayAPI collector (no project permissions)"
}

resource "google_compute_instance" "stream" {
  name         = var.instance_name
  machine_type = "e2-micro" # always-free tier, one per month
  zone         = var.zone

  boot_disk {
    initialize_params {
      image = "debian-cloud/debian-12"
      # 30GB pd-standard is the free-tier allowance. pd-balanced is faster and
      # is NOT free -- an easy way to turn a $0 box into a billed one.
      size = 30
      type = "pd-standard"
    }
  }

  network_interface {
    network = "default"
    # An ephemeral public IP, needed only for EGRESS: the collector dials out
    # to ParlayAPI and never accepts a connection. No firewall rules are
    # created below, so nothing can reach it inbound except SSH via the
    # default network's rule.
    access_config {}
  }

  service_account {
    email = google_service_account.stream.email
    # No API access at all. The collector needs none.
    scopes = []
  }

  metadata = {
    # The key reaches the VM through instance metadata, which is visible to
    # anyone who can read the instance. That is acceptable for a single-tenant
    # box you own, and the upgrade path is Secret Manager -- noted in README.
    parlay_api_key   = var.parlay_api_key
    repo_url         = var.repo_url
    startup-script   = file("${path.module}/startup.sh")
    enable-oslogin   = "TRUE"
  }

  # Survives a host maintenance event rather than dying. Free tier requires a
  # non-preemptible instance, so this is standard scheduling.
  scheduling {
    automatic_restart   = true
    on_host_maintenance = "MIGRATE"
    preemptible         = false
  }

  labels = {
    app = "algo-stream"
  }

  # The startup script installs and starts everything; changing it should
  # rebuild the box rather than leave a half-updated one.
  lifecycle {
    create_before_destroy = false
  }
}

output "instance" {
  value = google_compute_instance.stream.name
}

output "external_ip" {
  value = google_compute_instance.stream.network_interface[0].access_config[0].nat_ip
}

output "ssh" {
  value = "gcloud compute ssh ${google_compute_instance.stream.name} --zone ${var.zone}"
}

output "logs" {
  value = "gcloud compute ssh ${google_compute_instance.stream.name} --zone ${var.zone} --command 'sudo journalctl -u algo-stream -f'"
}
