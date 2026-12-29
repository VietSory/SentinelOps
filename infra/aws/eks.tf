resource "aws_eks_cluster" "main" {
  name     = "${var.name_prefix}-${var.environment}"
  role_arn = aws_iam_role.cluster.arn
  version  = var.kubernetes_version

  dynamic "upgrade_policy" {
    for_each = var.cluster_support_type == null ? [] : [var.cluster_support_type]
    content {
      support_type = upgrade_policy.value
    }
  }

  vpc_config {
    subnet_ids              = aws_subnet.private[*].id
    endpoint_private_access = true

    # Baseline false: operators use private ingress or port-forward.
    endpoint_public_access = var.cluster_public_access
    public_access_cidrs    = var.cluster_public_access ? var.cluster_public_access_cidrs : null
  }

  # IRSA: each workload assumes its own scoped role, never a shared node role.
  access_config {
    authentication_mode                         = "API"
    bootstrap_cluster_creator_admin_permissions = false
  }

  encryption_config {
    provider {
      key_arn = aws_kms_key.main.arn
    }
    resources = ["secrets"]
  }

  enabled_cluster_log_types = ["api", "audit", "authenticator", "controllerManager", "scheduler"]

  depends_on = [
    aws_iam_role_policy_attachment.cluster,
    aws_cloudwatch_log_group.cluster,
  ]

  tags = { Name = "${var.name_prefix}-${var.environment}" }
}

data "tls_certificate" "cluster" {
  url = aws_eks_cluster.main.identity[0].oidc[0].issuer
}

resource "aws_iam_openid_connect_provider" "cluster" {
  url             = aws_eks_cluster.main.identity[0].oidc[0].issuer
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = [data.tls_certificate.cluster.certificates[0].sha1_fingerprint]
}

resource "aws_eks_node_group" "main" {
  cluster_name = aws_eks_cluster.main.name
  # A prefix (not a fixed name) lets a replacement group be created while an earlier one
  # with the same base name still exists, e.g. stuck in CREATING after a rejected instance type.
  node_group_name_prefix = "${var.name_prefix}-workers-"
  node_role_arn          = aws_iam_role.node.arn
  subnet_ids             = aws_subnet.private[*].id
  instance_types         = var.node_instance_types

  scaling_config {
    desired_size = var.node_desired_size
    min_size     = 1
    max_size     = var.node_max_size
  }

  update_config {
    max_unavailable = 1
    # MINIMAL replaces one node at a time without scaling up first, so an update
    # never needs vCPU quota beyond the configured node count.
    update_strategy = "MINIMAL"
  }

  depends_on = [
    aws_iam_role_policy_attachment.node_worker,
    aws_iam_role_policy_attachment.node_cni,
    aws_iam_role_policy_attachment.node_registry,
  ]

  tags = { Name = "${var.name_prefix}-workers" }
}

resource "aws_eks_addon" "pod_identity" {
  cluster_name  = aws_eks_cluster.main.name
  addon_name    = "eks-pod-identity-agent"
  addon_version = var.pod_identity_addon_version

  depends_on = [aws_eks_node_group.main]
}

# Opt-in only: Education relies on Kubernetes NetworkPolicy enforcement from AWS VPC CNI.
# On existing clusters, inspect `aws eks describe-addon --addon-name vpc-cni` and import/merge
# any custom configurationValues before apply; NONE/PRESERVE prevent silent overwrites, and
# preserve = true prevents removing pod networking if workspaces_enabled is later turned off.
resource "aws_eks_addon" "vpc_cni" {
  count                       = var.workspaces_enabled ? 1 : 0
  cluster_name                = aws_eks_cluster.main.name
  addon_name                  = "vpc-cni"
  addon_version               = var.vpc_cni_addon_version
  resolve_conflicts_on_create = "NONE"
  resolve_conflicts_on_update = "PRESERVE"
  preserve                    = true
  configuration_values = jsonencode({
    enableNetworkPolicy = "true"
  })

  depends_on = [aws_eks_node_group.main]
}

resource "aws_kms_key" "main" {
  description             = "${var.name_prefix} control plane envelope encryption"
  enable_key_rotation     = true
  deletion_window_in_days = 30
  policy                  = jsonencode(local.cloudwatch_key_policy)

  tags = { Name = "${var.name_prefix}-kms" }
}

resource "aws_kms_alias" "main" {
  name          = "alias/${var.name_prefix}-${var.environment}"
  target_key_id = aws_kms_key.main.key_id
}
