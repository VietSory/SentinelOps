variable "region" {
  description = "Single AWS region for the whole environment (TECHNICAL_SPEC §14)."
  type        = string

  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z]+)+-[0-9]$", var.region))
    error_message = "region must be an explicit AWS region id, for example eu-central-1."
  }
}

variable "allowed_account_ids" {
  description = "Explicit owner-confirmed account ids; the provider refuses any other account."
  type        = list(string)

  validation {
    condition     = length(var.allowed_account_ids) > 0 && alltrue([for id in var.allowed_account_ids : can(regex("^[0-9]{12}$", id))])
    error_message = "supply at least one 12-digit AWS account id so apply cannot target an unintended account."
  }
}

variable "environment" {
  description = "Deployment environment name; the MVP baseline is a single environment."
  type        = string
  default     = "prod"

  validation {
    condition     = contains(["dev", "staging", "prod"], var.environment)
    error_message = "environment must be dev, staging or prod."
  }
}

variable "name_prefix" {
  description = "Prefix for resource names."
  type        = string
  default     = "sentinelops"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,20}$", var.name_prefix))
    error_message = "name_prefix must be lowercase alphanumeric with hyphens, 3-21 characters."
  }
}

variable "vpc_cidr" {
  description = "VPC CIDR block."
  type        = string
  default     = "10.60.0.0/16"

  validation {
    condition     = can(cidrhost(var.vpc_cidr, 0))
    error_message = "vpc_cidr must be a valid IPv4 CIDR block."
  }
}

variable "availability_zone_count" {
  description = "Number of AZs. RDS and EKS both require at least two subnets."
  type        = number
  default     = 2

  validation {
    condition     = var.availability_zone_count >= 2 && var.availability_zone_count <= 3
    error_message = "availability_zone_count must be 2 or 3; the MVP baseline is a single small cluster."
  }
}

variable "kubernetes_version" {
  description = "EKS control plane version."
  type        = string
  default     = "1.36"

  validation {
    condition     = can(regex("^1\\.(3[0-9]|[4-9][0-9])$", var.kubernetes_version))
    error_message = "kubernetes_version must be an explicit supported 1.x minor version."
  }
}

variable "cluster_support_type" {
  description = "Optional EKS upgrade_policy support type (STANDARD or EXTENDED). Leave null to avoid implicitly changing existing clusters; set STANDARD on new demo clusters to avoid extended support charges."
  type        = string
  default     = null

  validation {
    condition     = var.cluster_support_type == null || contains(["STANDARD", "EXTENDED"], var.cluster_support_type)
    error_message = "cluster_support_type must be null, STANDARD, or EXTENDED."
  }
}

variable "node_instance_types" {
  description = "Managed node group instance types."
  type        = list(string)
  default     = ["t3.large"]

  validation {
    condition     = length(var.node_instance_types) > 0
    error_message = "supply at least one instance type."
  }
}

variable "node_desired_size" {
  description = "Desired managed node count. Keep the MVP cluster small to bound cost."
  type        = number
  default     = 2

  validation {
    condition     = var.node_desired_size >= 1 && var.node_desired_size <= 6
    error_message = "node_desired_size must be between 1 and 6 for the MVP cost envelope."
  }
}

variable "node_max_size" {
  description = "Maximum managed node count; a bounded ceiling is a cost control."
  type        = number
  default     = 4

  validation {
    condition     = var.node_max_size >= 1 && var.node_max_size <= 8
    error_message = "node_max_size must be between 1 and 8 for the MVP cost envelope."
  }
}

variable "cluster_public_access" {
  description = <<-EOT
    Whether the EKS API server is reachable from outside the VPC. The baseline is
    false: MVP operators reach the control API/UI through private ingress or
    port-forward (TECHNICAL_SPEC §14). Enabling this requires
    cluster_public_access_cidrs to be explicit and non-zero.
  EOT
  type        = bool
  default     = false
}

variable "cluster_public_access_cidrs" {
  description = "Explicit operator CIDRs when cluster_public_access is enabled. 0.0.0.0/0 is rejected."
  type        = list(string)
  default     = []

  validation {
    condition     = !contains(var.cluster_public_access_cidrs, "0.0.0.0/0")
    error_message = "an unrestricted 0.0.0.0/0 EKS public endpoint is not an accepted configuration."
  }

  # Enabling public access without naming operator CIDRs would silently expose
  # the API server to the internet.
  validation {
    condition     = !var.cluster_public_access || length(var.cluster_public_access_cidrs) > 0
    error_message = "cluster_public_access requires explicit cluster_public_access_cidrs."
  }
}

variable "ebs_csi_addon_version" {
  description = "Explicit aws-ebs-csi-driver addon version; unpinned addons drift between applies."
  type        = string
  default     = "v1.68.0-eksbuild.1"

  validation {
    condition     = can(regex("^v[0-9]+\\.[0-9]+\\.[0-9]+-eksbuild\\.[0-9]+$", var.ebs_csi_addon_version))
    error_message = "ebs_csi_addon_version must be an explicit vX.Y.Z-eksbuild.N version."
  }
}

variable "pod_identity_addon_version" {
  description = "Explicit eks-pod-identity-agent addon version; unpinned addons drift between applies."
  type        = string
  default     = "v1.4.1-eksbuild.3"

  validation {
    condition     = can(regex("^v[0-9]+\\.[0-9]+\\.[0-9]+-eksbuild\\.[0-9]+$", var.pod_identity_addon_version))
    error_message = "pod_identity_addon_version must be an explicit vX.Y.Z-eksbuild.N version."
  }
}

variable "vpc_cni_addon_version" {
  description = "Optional explicit vpc-cni addon version (vX.Y.Z-eksbuild.N). Leave null to keep the running cluster version when workspaces_enabled enables NetworkPolicy."
  type        = string
  default     = null

  validation {
    condition     = var.vpc_cni_addon_version == null || can(regex("^v[0-9]+\\.[0-9]+\\.[0-9]+-eksbuild\\.[0-9]+$", var.vpc_cni_addon_version))
    error_message = "vpc_cni_addon_version must be null or an explicit vX.Y.Z-eksbuild.N version."
  }
}

variable "database_engine_version" {
  description = "Explicit PostgreSQL major.minor version; the local baseline is PostgreSQL 16."
  type        = string
  default     = "16.10"

  validation {
    condition     = can(regex("^1[6-9]\\.[0-9]+$", var.database_engine_version))
    error_message = "database_engine_version must be an explicit PostgreSQL 16+ version."
  }
}

variable "database_deletion_protection" {
  description = "Deletion protection for the audit/IER store. Disable only for a deliberate teardown."
  type        = bool
  default     = true
}

variable "database_skip_final_snapshot" {
  description = "Skip the final database snapshot for a disposable environment."
  type        = bool
  default     = false
}

variable "database_instance_class" {
  description = "RDS instance class for the control database."
  type        = string
  default     = "db.t4g.medium"
}

variable "database_multi_az" {
  description = "Multi-AZ control database. null follows availability_zone_count; false for free plan accounts."
  type        = bool
  default     = null
}

variable "database_storage_autoscaling" {
  description = "Let RDS grow storage up to twice the allocation; disable to keep a fixed size and cost bound."
  type        = bool
  default     = true
}

variable "database_allocated_storage_gb" {
  description = "RDS allocated storage in GiB."
  type        = number
  default     = 50

  validation {
    condition     = var.database_allocated_storage_gb >= 20 && var.database_allocated_storage_gb <= 500
    error_message = "database_allocated_storage_gb must be between 20 and 500 for the MVP envelope."
  }
}

variable "database_backup_retention_days" {
  description = "RDS automated backup retention. Zero would disable backups for the audit store."
  type        = number
  default     = 7

  validation {
    condition     = var.database_backup_retention_days >= 1 && var.database_backup_retention_days <= 35
    error_message = "the control database holds IER revisions and audit; retention must be 1-35 days."
  }
}

variable "log_retention_days" {
  description = "CloudWatch Logs retention. Reports must cite evidence that is still retrievable."
  type        = number
  default     = 30

  validation {
    condition     = contains([1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731], var.log_retention_days)
    error_message = "log_retention_days must be an AWS-supported retention value and must not be unlimited."
  }
}

variable "artifact_noncurrent_retention_days" {
  description = "How long superseded artifact versions are kept in S3 before expiry."
  type        = number
  default     = 90

  validation {
    condition     = var.artifact_noncurrent_retention_days >= 30
    error_message = "keep superseded dataset/model versions at least 30 days so a release remains reproducible."
  }
}

variable "bedrock_model_ids" {
  description = <<-EOT
    Explicit Bedrock model ids the explanation workload may invoke. Empty means the
    explanation role gets no invoke permission at all, which is the correct state
    until model access is granted. Wildcards are rejected: the invocation must be
    bounded to a specific model and region (TECHNICAL_SPEC §14).
  EOT
  type        = list(string)
  default     = []

  validation {
    condition     = alltrue([for id in var.bedrock_model_ids : !can(regex("[*?]", id))])
    error_message = "Bedrock model ids must be explicit; a wildcard model grant is not accepted."
  }

  validation {
    condition = alltrue([for id in var.bedrock_model_ids :
      can(regex("^[A-Za-z0-9][A-Za-z0-9._:/-]{0,2047}$", id))
    && !can(regex(":prompt(?:/|-router/)", id))])
    error_message = "Bedrock model ids must be explicit foundation or inference-profile identities."
  }
}

variable "bedrock_resource_arns" {
  description = "Explicit Bedrock inference-profile and cross-region foundation-model ARNs required by a selected profile."
  type        = list(string)
  default     = []

  validation {
    condition = alltrue([for arn in var.bedrock_resource_arns :
      can(regex("^arn:aws:bedrock:[a-z0-9-]+:[0-9]{12}:inference-profile/[A-Za-z0-9._:/-]+$", arn))
    || can(regex("^arn:aws:bedrock:[a-z0-9-]+::foundation-model/[A-Za-z0-9._:/-]+$", arn))])
    error_message = "Bedrock resource ARNs must explicitly name an inference profile or foundation model; wildcards are rejected."
  }
}

variable "bedrock_trusted_service_account_subjects" {
  description = "Exact additional Kubernetes OIDC subject strings allowed to assume the explanation role."
  type        = list(string)
  default     = []

  validation {
    condition = (length(distinct(var.bedrock_trusted_service_account_subjects)) == length(var.bedrock_trusted_service_account_subjects)
      && alltrue([for subject in var.bedrock_trusted_service_account_subjects :
    can(regex("^system:serviceaccount:[a-z0-9][a-z0-9-]{0,62}:[a-z0-9][a-z0-9-]{0,62}$", subject))]))
    error_message = "Bedrock trust additions must be exact, unique Kubernetes service-account subjects."
  }
}

variable "xray_fixed_sampling_rate" {
  description = "Explicit X-Ray sampled fraction; affects both cost and how source coverage is read."
  type        = number
  default     = 0.1

  validation {
    condition     = var.xray_fixed_sampling_rate > 0 && var.xray_fixed_sampling_rate <= 1
    error_message = "xray_fixed_sampling_rate must be greater than 0 and at most 1."
  }
}

variable "monthly_budget_usd" {
  description = "Owner-confirmed monthly budget for the cost guardrail alarm."
  type        = number
  default     = 300

  validation {
    condition     = var.monthly_budget_usd > 0
    error_message = "supply the owner-confirmed monthly budget so the cost guardrail is meaningful."
  }
}

variable "budget_notification_emails" {
  description = "Addresses notified by the budget guardrail before cost accumulates."
  type        = list(string)
  default     = []
}

variable "edge_enabled" {
  description = "Opt-in demo CloudFront VPC origin and internal ALB; requires operator identity."
  type        = bool
  default     = false
}

variable "edge_vpc_origin_bootstrap" {
  description = "Temporary first-origin phase: permit only CloudFront's managed prefix list; distribution stays disabled. Restore false after VPC origin creates its service SG."
  type        = bool
  default     = false
}

variable "edge_waf_enabled" {
  description = "Optional regional WAF on the internal ALB, with an origin-IP rate bound."
  type        = bool
  default     = false
}

variable "edge_api_node_port" {
  description = "Dedicated NodePort Service for the authenticated control API/UI, never a commerce service."
  type        = number
  default     = 30080
  validation {
    condition     = floor(var.edge_api_node_port) == var.edge_api_node_port && var.edge_api_node_port >= 30000 && var.edge_api_node_port <= 32767
    error_message = "API NodePort must be an integer in 30000-32767."
  }
}

variable "edge_grafana_node_port" {
  description = "Dedicated NodePort Service for Grafana, serving /grafana without stripping the prefix."
  type        = number
  default     = 30300
  validation {
    condition     = floor(var.edge_grafana_node_port) == var.edge_grafana_node_port && var.edge_grafana_node_port >= 30000 && var.edge_grafana_node_port <= 32767 && var.edge_grafana_node_port != var.edge_api_node_port
    error_message = "Grafana NodePort must be an integer in 30000-32767, different from the API NodePort."
  }
}

variable "workspaces_enabled" {
  description = "Opt-in isolated Education workspace CloudFront distribution, NodePort, Cognito client, and workspace groups; requires edge_enabled and operator_identity_enabled."
  type        = bool
  default     = false

  validation {
    condition     = !var.workspaces_enabled || (var.edge_enabled && var.operator_identity_enabled)
    error_message = "workspaces_enabled requires both edge_enabled and operator_identity_enabled."
  }
}

variable "edge_education_node_port" {
  description = "Dedicated NodePort Service for the Education workspace API/UI when workspaces_enabled is true."
  type        = number
  default     = 30083
  validation {
    condition = (
      floor(var.edge_education_node_port) == var.edge_education_node_port &&
      var.edge_education_node_port >= 30000 &&
      var.edge_education_node_port <= 32767 &&
      (!var.workspaces_enabled || (
        var.edge_education_node_port != var.edge_api_node_port &&
        var.edge_education_node_port != var.edge_grafana_node_port
      ))
    )
    error_message = "Education NodePort must be an integer in 30000-32767 and, when workspaces_enabled is true, differ from the API and Grafana NodePorts."
  }
}

variable "demo_alert_emails" {
  description = "Recipients of demo alert emails (SNS email subscriptions). Provide outside Git, e.g. TF_VAR_demo_alert_emails."
  type        = list(string)
  default     = []
  sensitive   = true
  validation {
    condition     = alltrue([for address in var.demo_alert_emails : can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", address))])
    error_message = "demo_alert_emails must contain email addresses only."
  }
}
