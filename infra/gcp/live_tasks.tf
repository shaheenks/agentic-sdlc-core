# The nightly live tasks (DEC-0031, DEC-0032): a Cloud Run job on a schedule that runs each SDLC stage from a fixed
# input on the test team `live-tasks` as its test user, and a small target service for the operations stages.
#
# The job's account:
# - opens sessions on the user_agent engine as the test user, as sdlc_ui does (it could name any user, like sdlc_ui:
#   a trust kept to development and recorded in DEC-0032), and reads the event engines' sessions of the system user;
# - calls the judge model (aiplatform.user);
# - sends simulated events to the event gateway, which knows it as the `live_tasks` caller (identity.yaml);
# - reads the event runner's records under events/runs/ of the event gateway's bucket and creates results under
#   evaluations/live/ of the artifact bucket;
# - deploys a new revision of the target service and invokes it, and nothing else on Cloud Run;
# - reads two secrets: a GitHub token limited to the two test repositories and a Jira token of the test project.
# Created once var.live_tasks_image is set; the schedule once var.live_tasks_schedule is too.

locals {
  live_on          = var.live_tasks_image != ""
  live_target_name = "${local.prefix}-live-target"
  live_job_name    = "${local.prefix}-live-tasks"
  live_runs_prefix = "events/runs/"
  live_results     = "evaluations/live/"
  live_sa          = google_service_account.component["live_tasks"].email
}

resource "google_project_iam_member" "live_tasks" {
  for_each = local.live_on ? toset(["roles/aiplatform.user", "roles/aiplatform.sessionUser"]) : toset([])
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${local.live_sa}"
}

resource "google_storage_bucket_iam_member" "live_tasks_runs" {
  count  = local.live_on ? 1 : 0
  bucket = google_storage_bucket.events.name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${local.live_sa}"
  condition {
    title       = "live-tasks-runs"
    description = "Only the event runner's records under ${local.live_runs_prefix}"
    expression  = "resource.name.startsWith(\"${local.events_objects}/${local.live_runs_prefix}\")"
  }
}

resource "google_storage_bucket_iam_member" "live_tasks_results" {
  count  = local.live_on ? 1 : 0
  bucket = google_storage_bucket.artifacts.name
  role   = "roles/storage.objectCreator"
  member = "serviceAccount:${local.live_sa}"
  condition {
    title       = "live-tasks-results"
    description = "Only new objects under ${local.live_results}"
    expression  = "resource.name.startsWith(\"${local.artifact_objects}/${local.live_results}\")"
  }
}

# The target: `/fail` answers 500 on purpose, so the nightly burst opens a real 5xx alert; each night's new revision
# starts a real deployment check. No public invoker; its account holds no role.
resource "google_cloud_run_v2_service" "live_target" {
  count               = local.live_on ? 1 : 0
  name                = local.live_target_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.component["live_target"].email
    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }
    containers {
      image = var.live_tasks_image
      env {
        name  = "LIVE_TASKS_COMMAND"
        value = "serve-target"
      }
      resources {
        limits   = { cpu = "1", memory = "256Mi" }
        cpu_idle = true # CPU only while serving a request (needed below 512 MiB)
      }
    }
  }

  # The job sets the template's `live-night` label each night to make a new revision; that is not drift.
  lifecycle {
    ignore_changes = [template[0].labels, client, client_version]
  }
}

resource "google_cloud_run_v2_service_iam_member" "live_target" {
  for_each = local.live_on ? toset(["roles/run.developer", "roles/run.invoker"]) : toset([])
  name     = google_cloud_run_v2_service.live_target[0].name
  location = var.region
  role     = each.value
  member   = "serviceAccount:${local.live_sa}"
}

# Deploying a revision runs it as the target's account, which the job may therefore act as.
resource "google_service_account_iam_member" "live_tasks_deploys_target" {
  count              = local.live_on ? 1 : 0
  service_account_id = google_service_account.component["live_target"].name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${local.live_sa}"
}

# A deployment resolves the revision's image, so the job must be able to read it.
resource "google_artifact_registry_repository_iam_member" "live_tasks_reads_images" {
  count      = local.live_on ? 1 : 0
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${local.live_sa}"
}

resource "google_cloud_run_v2_job" "live_tasks" {
  count               = local.live_on ? 1 : 0
  name                = local.live_job_name
  location            = var.region
  deletion_protection = false

  template {
    task_count = 1
    template {
      service_account = local.live_sa
      timeout         = "7200s"
      max_retries     = 0 # a night is not repeated: its fresh commits and merges are not idempotent

      containers {
        image = var.live_tasks_image
        resources {
          limits = { cpu = "1", memory = "1Gi" }
        }

        dynamic "env" {
          for_each = {
            SDLC_ENV                = var.env
            SDLC_COMMIT             = element(split(":", var.live_tasks_image), length(split(":", var.live_tasks_image)) - 1)
            GOOGLE_CLOUD_PROJECT    = var.project_id
            REGION                  = var.region
            USER_AGENT_ENGINE       = var.agent_engine
            EVENT_AGENT_ENGINE      = var.event_agent_engine
            OPERATIONS_AGENT_ENGINE = var.operations_agent_engine
            EVENT_GATEWAY_URL       = local.event_gateway_url
            ARTIFACT_BUCKET         = google_storage_bucket.artifacts.name
            EVENTS_BUCKET           = google_storage_bucket.events.name
            TARGET_URL              = google_cloud_run_v2_service.live_target[0].uri
            LIVE_USER_ID            = var.live_user_id
            LIVE_USER_EMAIL         = var.live_user_email
            LIVE_JIRA_URL           = var.live_jira_url
            LIVE_JIRA_EMAIL         = var.live_jira_email
            JUDGE_MODEL             = var.live_tasks_judge_model
            MODEL_LOCATION          = "eu"
          }
          content {
            name  = env.key
            value = env.value
          }
        }
        env {
          name = "LIVE_GITHUB_TOKEN"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.platform["live-tasks-github"].secret_id
              version = "latest"
            }
          }
        }
        env {
          name = "LIVE_JIRA_TOKEN"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.platform["live-tasks-jira"].secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  depends_on = [google_secret_manager_secret_iam_member.readers, google_project_iam_member.live_tasks]
}

# Who may start a night by hand (gcloud run jobs execute), and the schedule, which calls as the job's own account.
resource "google_cloud_run_v2_job_iam_member" "live_tasks_runners" {
  for_each = local.live_on ? toset(concat(var.live_tasks_runners, ["serviceAccount:${local.live_sa}"])) : toset([])
  name     = google_cloud_run_v2_job.live_tasks[0].name
  location = var.region
  role     = "roles/run.invoker"
  member   = each.value
}

resource "google_cloud_scheduler_job" "live_tasks" {
  count     = local.live_on && var.live_tasks_schedule != "" ? 1 : 0
  name      = local.live_job_name
  region    = var.region
  schedule  = var.live_tasks_schedule
  time_zone = var.live_tasks_time_zone

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.live_tasks[0].name}:run"
    oauth_token {
      service_account_email = local.live_sa
    }
  }

  depends_on = [google_project_service.apis, google_cloud_run_v2_job_iam_member.live_tasks_runners]
}
