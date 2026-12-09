# Evaluation (DEC-0031): CI runs the agents' recorded cases with the real model on Vertex AI as a dedicated service
# account, reached through Workload Identity Federation from this repository's workflows only. The account can call
# the models and write results under evaluations/ of the artifact bucket, and nothing else. Pull requests from forks
# get no token and skip the cases.
#
# Steps: set ci_github_repository (owner/name) and apply; then give the repository the secrets the workflow reads
# (terraform output evaluation_ci): GCP_EVAL_PROVIDER, GCP_EVAL_SERVICE_ACCOUNT, GCP_EVAL_PROJECT and
# GCP_EVAL_RESULTS. With billing_account set, a budget on the project's Vertex AI spend alerts the billing admins.

locals {
  evaluation_on      = var.ci_github_repository != ""
  evaluations_prefix = "evaluations/"
}

resource "google_project_service" "evaluation_apis" {
  for_each = toset(local.evaluation_on ? [
    "iamcredentials.googleapis.com", "sts.googleapis.com", "billingbudgets.googleapis.com",
  ] : [])
  service            = each.value
  disable_on_destroy = false
}

resource "google_iam_workload_identity_pool" "ci" {
  count                     = local.evaluation_on ? 1 : 0
  workload_identity_pool_id = "${local.prefix}-ci"
  display_name              = "${local.prefix} CI"
  description               = "GitHub Actions of ${var.ci_github_repository} (DEC-0031)"
  depends_on                = [google_project_service.evaluation_apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  count                              = local.evaluation_on ? 1 : 0
  workload_identity_pool_id          = google_iam_workload_identity_pool.ci[0].workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub Actions"
  attribute_mapping = {
    "google.subject"       = "assertion.sub"
    "attribute.repository" = "assertion.repository"
    "attribute.ref"        = "assertion.ref"
  }
  # Only this repository's workflows; a fork's pull request gets no ID token at all.
  attribute_condition = "assertion.repository == \"${var.ci_github_repository}\""
  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account" "evaluation" {
  count        = local.evaluation_on ? 1 : 0
  account_id   = "${local.prefix}-evaluation"
  display_name = "evaluation (${var.env})"
  description  = "CI's recorded agent cases (DEC-0031): calls the models and writes results under evaluations/, nothing else."
  depends_on   = [google_project_service.apis]
}

resource "google_service_account_iam_member" "evaluation_ci" {
  count              = local.evaluation_on ? 1 : 0
  service_account_id = google_service_account.evaluation[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/${google_iam_workload_identity_pool.ci[0].name}/attribute.repository/${var.ci_github_repository}"
}

# The models only: generateContent on publisher models needs aiplatform.endpoints.predict, which roles/aiplatform.user
# would grant together with every other Vertex AI resource of the project, Agent Runtime's engines included.
resource "google_project_iam_custom_role" "model_caller" {
  count       = local.evaluation_on ? 1 : 0
  role_id     = "${replace(local.prefix, "-", "_")}_model_caller"
  title       = "${local.prefix} model caller"
  description = "Calls Vertex AI's models and nothing else (DEC-0031)."
  permissions = ["aiplatform.endpoints.predict"]
}

resource "google_project_iam_member" "evaluation_models" {
  count   = local.evaluation_on ? 1 : 0
  project = var.project_id
  role    = google_project_iam_custom_role.model_caller[0].name
  member  = "serviceAccount:${google_service_account.evaluation[0].email}"
}

# Results: create only, under evaluations/ (kept 90 days by the artifact bucket's lifecycle rule).
resource "google_storage_bucket_iam_member" "evaluation_results" {
  count  = local.evaluation_on ? 1 : 0
  bucket = google_storage_bucket.artifacts.name
  role   = "roles/storage.objectCreator"
  member = "serviceAccount:${google_service_account.evaluation[0].email}"
  condition {
    title       = "evaluation-results"
    description = "Only new objects under ${local.evaluations_prefix}"
    expression  = "resource.name.startsWith(\"${local.artifact_objects}/${local.evaluations_prefix}\")"
  }
}

# Budget: a budget cannot filter by caller, so it covers the project's whole Vertex AI spend (agents included); its
# thresholds e-mail the billing account's admins.

resource "google_billing_budget" "evaluation" {
  provider        = google.billing
  count           = local.evaluation_on && var.billing_account != "" ? 1 : 0
  billing_account = var.billing_account
  display_name    = "${local.prefix} Vertex AI"
  budget_filter {
    projects = ["projects/${data.google_project.this.number}"]
    services = ["services/C7E2-9256-1C43"] # Vertex AI
  }
  amount {
    specified_amount {
      units = tostring(var.vertex_ai_monthly_budget)
    }
  }
  dynamic "threshold_rules" {
    for_each = [0.5, 0.9, 1.0]
    content {
      threshold_percent = threshold_rules.value
    }
  }
  depends_on = [google_project_service.evaluation_apis]
}
