variable "project_id" {
  description = "GCP project id, e.g. algo-betting-4711"
  type        = string
}

variable "region" {
  description = <<-EOT
    Must be us-west1, us-central1 or us-east1 for the always-free e2-micro.
    Any other region bills at the normal rate -- this is the single easiest way
    to turn a $0 box into roughly $7/month without noticing.
  EOT
  type        = string
  default     = "us-central1"

  validation {
    condition     = contains(["us-west1", "us-central1", "us-east1"], var.region)
    error_message = "Free tier only covers us-west1, us-central1 and us-east1."
  }
}

variable "zone" {
  description = "Zone within the region, e.g. us-central1-a"
  type        = string
  default     = "us-central1-a"
}

variable "instance_name" {
  type    = string
  default = "algo-stream"
}

variable "parlay_api_key" {
  description = <<-EOT
    ParlayAPI key. Passed to the VM via instance metadata.

    This value lands in terraform.tfstate in plaintext, which is why
    *.tfstate and *.tfvars are gitignored. Do not commit either.
  EOT
  type        = string
  sensitive   = true
}

variable "repo_url" {
  description = "Git URL the VM clones. Public HTTPS, or set up a deploy key."
  type        = string
  default     = "https://github.com/MattSeminaro1/algo_sports_betting.git"
}
