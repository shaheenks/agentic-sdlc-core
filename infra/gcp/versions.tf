terraform {
  required_version = ">= 1.9"
  required_providers {
    google = { source = "hashicorp/google", version = ">= 6.20, < 8.0" }
  }
  # Bucket and prefix come from <env>.gcs.tfbackend: terraform init -backend-config=dev.gcs.tfbackend
  backend "gcs" {}
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# The Budgets API bills its calls to a quota project, which user credentials (ADC) do not carry (evaluation.tf).
provider "google" {
  alias                 = "billing"
  project               = var.project_id
  region                = var.region
  user_project_override = true
  billing_project       = var.project_id
}
