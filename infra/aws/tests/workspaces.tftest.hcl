# Offline only. Terraform test evaluates plans with both providers mocked.
mock_provider "aws" {
  override_during = plan
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012" }
  }
  mock_data "aws_availability_zones" {
    defaults = { names = ["ap-southeast-1a", "ap-southeast-1b", "ap-southeast-1c"] }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_resource "aws_iam_role" {
    defaults = { arn = "arn:aws:iam::123456789012:role/software-fixture" }
  }
  mock_resource "aws_cloudwatch_log_group" {
    defaults = { arn = "arn:aws:logs:ap-southeast-1:123456789012:log-group:/software-fixture" }
  }
  mock_resource "aws_kms_key" {
    defaults = { arn = "arn:aws:kms:ap-southeast-1:123456789012:key/11111111-2222-3333-4444-555555555555" }
  }
  mock_resource "aws_iam_openid_connect_provider" {
    defaults = { arn = "arn:aws:iam::123456789012:oidc-provider/oidc.eks.ap-southeast-1.amazonaws.com/id/FIXTURE" }
  }
  mock_resource "aws_eks_cluster" {
    defaults = { identity = [{ oidc = [{ issuer = "https://oidc.eks.ap-southeast-1.amazonaws.com/id/FIXTURE" }] }] }
  }
  mock_resource "aws_eks_node_group" {
    defaults = { resources = [{ autoscaling_groups = [{ name = "eks-demo-fixture" }] }] }
  }
  mock_resource "aws_db_instance" {
    defaults = { master_user_secret = [{ secret_arn = "arn:aws:secretsmanager:ap-southeast-1:123456789012:secret:fixture" }] }
  }
  mock_resource "aws_lb" {
    defaults = {
      arn      = "arn:aws:elasticloadbalancing:ap-southeast-1:123456789012:loadbalancer/app/fixture/1111111111111111"
      dns_name = "internal-fixture.ap-southeast-1.elb.amazonaws.com"
    }
  }
  mock_resource "aws_subnet" {
    defaults = { id = "subnet-11111111111111111" }
  }
  mock_resource "aws_security_group" {
    defaults = { id = "sg-11111111111111111" }
  }
  mock_resource "aws_cloudfront_vpc_origin" {
    defaults = { id = "vo_fixture" }
  }
  mock_resource "aws_lb_target_group" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ap-southeast-1:123456789012:targetgroup/fixture/1111111111111111" }
  }
  mock_resource "aws_lb_listener" {
    defaults = { arn = "arn:aws:elasticloadbalancing:ap-southeast-1:123456789012:listener/app/fixture/1111111111111111/2222222222222222" }
  }
  mock_resource "aws_cloudfront_function" {
    defaults = { arn = "arn:aws:cloudfront::123456789012:function/fixture" }
  }
  mock_resource "aws_cloudfront_distribution" {
    defaults = { domain_name = "d123fixture.cloudfront.net" }
  }
  mock_resource "aws_cognito_user_pool" {
    defaults = {
      id       = "ap-southeast-1_FIXTURE"
      endpoint = "cognito-idp.ap-southeast-1.amazonaws.com/ap-southeast-1_FIXTURE"
    }
  }
  mock_resource "aws_cognito_user_pool_client" {
    defaults = { id = "client-fixture-id" }
  }
}
mock_provider "tls" {
  override_during = plan
  mock_data "tls_certificate" {
    defaults = { certificates = [{ sha1_fingerprint = "1111111111111111111111111111111111111111" }] }
  }
}
variables {
  region              = "ap-southeast-1"
  allowed_account_ids = ["123456789012"]
  environment         = "dev"
}

run "workspaces_off_by_default" {
  command = plan
  assert {
    condition = (
      length(aws_cloudfront_distribution.education) == 0 &&
      length(aws_cloudfront_function.education_paths) == 0 &&
      length(aws_lb_listener_rule.education_deny) == 0 &&
      length(aws_lb_listener_rule.education_allow) == 0 &&
      length(aws_lb_listener_rule.education_fallback_deny) == 0 &&
      length(aws_lb_listener_rule.education_workspace_allow) == 0 &&
      length(aws_cognito_user_pool_client.education) == 0 &&
      length(aws_cognito_user_group.workspace) == 0 &&
      length(aws_eks_addon.vpc_cni) == 0 &&
      output.workspace_binding == null
    )
    error_message = "Workspace resources and output must remain absent when workspaces_enabled is false."
  }
}

run "workspaces_requires_edge_and_identity" {
  command = plan
  variables {
    workspaces_enabled = true
  }
  expect_failures = [var.workspaces_enabled]
}

run "workspaces_requires_identity" {
  command = plan
  variables {
    workspaces_enabled = true
    edge_enabled       = true
  }
  expect_failures = [var.workspaces_enabled, aws_lb.edge]
}

run "workspaces_requires_edge" {
  command = plan
  variables {
    workspaces_enabled        = true
    operator_identity_enabled = true
    operator_callback_urls    = ["https://ops.example/ui/callback"]
  }
  expect_failures = [var.workspaces_enabled]
}

run "education_nodeport_overlap_allowed_when_workspaces_disabled" {
  command = plan
  variables {
    edge_education_node_port = 30080
  }
  assert {
    condition     = output.workspace_binding == null
    error_message = "Unused Education NodePort must not block existing API/Grafana ports while workspaces_enabled is false."
  }
}

run "education_nodeport_must_differ_from_api" {
  command = plan
  variables {
    edge_enabled              = true
    operator_identity_enabled = true
    workspaces_enabled        = true
    edge_education_node_port  = 30080
  }
  expect_failures = [var.edge_education_node_port]
}

run "education_nodeport_must_differ_from_grafana" {
  command = plan
  variables {
    edge_enabled              = true
    operator_identity_enabled = true
    workspaces_enabled        = true
    edge_education_node_port  = 30300
  }
  expect_failures = [var.edge_education_node_port]
}

run "education_nodeport_must_be_in_range" {
  command = plan
  variables {
    edge_education_node_port = 80
  }
  expect_failures = [var.edge_education_node_port]
}

run "workspaces_enabled_isolated_edge_and_cognito" {
  command = plan
  variables {
    edge_enabled              = true
    operator_identity_enabled = true
    workspaces_enabled        = true
  }
  assert {
    condition = (
      aws_lb_target_group.edge["education"].port == 30083 &&
      aws_lb_target_group.edge["education"].target_type == "instance" &&
      aws_lb_target_group.edge["education"].health_check[0].path == "/health" &&
      aws_autoscaling_attachment.edge["education"].autoscaling_group_name == "eks-demo-fixture" &&
      aws_vpc_security_group_egress_rule.edge_to_nodes["education"].from_port == 30083 &&
      aws_vpc_security_group_ingress_rule.edge_node_ports["education"].from_port == 30083
    )
    error_message = "Education backend must use dedicated NodePort 30083 with /health and ASG attachment."
  }
  assert {
    condition = (
      aws_cloudfront_distribution.education[0].enabled &&
      one(aws_cloudfront_distribution.education[0].origin).vpc_origin_config[0].vpc_origin_id == aws_cloudfront_vpc_origin.edge[0].id &&
      aws_cloudfront_distribution.education[0].default_cache_behavior[0].viewer_protocol_policy == "https-only" &&
      aws_cloudfront_distribution.education[0].default_cache_behavior[0].cache_policy_id == "4135ea2d-6df8-44a3-9df3-4b5a84be39ad" &&
      aws_cloudfront_distribution.education[0].default_cache_behavior[0].origin_request_policy_id == "216adef6-5c7f-47e4-b989-5492eafa07d3" &&
      one(aws_cloudfront_distribution.education[0].default_cache_behavior[0].function_association).function_arn == aws_cloudfront_function.education_paths[0].arn &&
      toset([for b in aws_cloudfront_distribution.education[0].ordered_cache_behavior : b.path_pattern]) == toset(["/ui/assets/*", "/v1/*", "/ui/*"]) &&
      length(aws_cloudfront_distribution.education[0].custom_error_response) == 11 &&
      alltrue([for err in aws_cloudfront_distribution.education[0].custom_error_response : err.error_caching_min_ttl == 0])
    )
    error_message = "Education CloudFront distribution must reuse the VPC origin with HTTPS-only uncached filtering."
  }
  assert {
    condition = (
      aws_lb_listener_rule.edge_allow_grafana_jaeger_module[0].priority == 1 &&
      aws_lb_listener_rule.edge_deny[0].priority == 2 &&
      aws_lb_listener_rule.education_deny[0].priority == 3 &&
      aws_lb_listener_rule.education_allow[0].priority == 4 &&
      aws_lb_listener_rule.education_fallback_deny[0].priority == 5 &&
      aws_lb_listener_rule.education_workspace_allow[0].priority == 6 &&
      aws_lb_listener_rule.education_workspace_allow[0].priority > aws_lb_listener_rule.edge_deny[0].priority &&
      aws_lb_listener_rule.education_workspace_allow[0].priority < aws_lb_listener_rule.edge_allow["api"].priority &&
      aws_lb_listener_rule.education_fallback_deny[0].priority < aws_lb_listener_rule.edge_allow["api"].priority &&
      aws_lb_listener_rule.education_workspace_allow[0].action[0].type == "forward" &&
      aws_lb_listener_rule.education_workspace_allow[0].action[0].target_group_arn == aws_lb_target_group.edge["education"].arn &&
      one([for c in aws_lb_listener_rule.education_workspace_allow[0].condition : c.host_header[0].values if length(c.host_header) > 0]) == toset([aws_cloudfront_distribution.edge[0].domain_name]) &&
      one([for c in aws_lb_listener_rule.education_workspace_allow[0].condition : c.path_pattern[0].values if length(c.path_pattern) > 0]) == toset(["/v1/workspaces/education/ui/auth-config", "/v1/workspaces/education/v1/admin/*", "/v1/workspaces/education/v1/operations/*"]) &&
      one([for c in aws_lb_listener_rule.edge_allow_grafana_jaeger_module[0].condition : c.host_header[0].values if length(c.host_header) > 0]) == toset([aws_cloudfront_distribution.edge[0].domain_name]) &&
      aws_lb_listener_rule.education_fallback_deny[0].action[0].type == "fixed-response" &&
      aws_lb_listener_rule.education_fallback_deny[0].action[0].fixed_response[0].status_code == "403" &&
      one([for c in aws_lb_listener_rule.education_allow[0].condition : c.path_pattern[0].values if length(c.path_pattern) > 0]) == toset(["/ui", "/ui/*", "/v1/*"]) &&
      one([for c in aws_lb_listener_rule.education_allow[0].condition : c.host_header[0].values if length(c.host_header) > 0]) == toset([aws_cloudfront_distribution.education[0].domain_name]) &&
      one([for c in aws_lb_listener_rule.education_fallback_deny[0].condition : c.host_header[0].values if length(c.host_header) > 0]) == toset([aws_cloudfront_distribution.education[0].domain_name])
    )
    error_message = "Education host rules must use priorities 3-5 ahead of shared rules, preserve priorities 1-2, and bind priority 1 to the Ecommerce host."
  }
  assert {
    condition = (
      aws_cognito_user_pool_client.operator[0].allowed_oauth_scopes == toset(["openid", "sentinelops/incidents.read", "sentinelops/remediation.approve", "sentinelops/admin.write"]) &&
      aws_cognito_user_pool_client.operator[0].logout_urls == toset(["https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/", "https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/admin/"]) &&
      !aws_cognito_user_pool_client.education[0].generate_secret &&
      aws_cognito_user_pool_client.education[0].allowed_oauth_flows == toset(["code"]) &&
      aws_cognito_user_pool_client.education[0].allowed_oauth_scopes == toset(["openid", "sentinelops/incidents.read", "sentinelops/admin.write"]) &&
      aws_cognito_user_pool_client.education[0].callback_urls == toset(["https://${aws_cloudfront_distribution.education[0].domain_name}/ui/callback", "https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/callback"]) &&
      aws_cognito_user_pool_client.education[0].logout_urls == toset(["https://${aws_cloudfront_distribution.education[0].domain_name}/ui/", "https://${aws_cloudfront_distribution.education[0].domain_name}/ui/admin/", "https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/", "https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/admin/"]) &&
      (aws_cognito_user_pool_client.grafana[0].logout_urls == null || length(aws_cognito_user_pool_client.grafana[0].logout_urls) == 0) &&
      toset(keys(aws_cognito_user_group.workspace)) == toset(["ecommerce-operators", "ecommerce-admins", "education-operators", "education-admins"]) &&
      output.workspace_binding.education_domain == aws_cloudfront_distribution.education[0].domain_name &&
      output.workspace_binding.education_node_port == 30083 &&
      output.workspace_binding.education_audience == aws_cognito_user_pool_client.education[0].id
    )
    error_message = "Cognito scopes, logout URLs, Education client, fixed workspace groups, and workspace_binding output must match contract."
  }
  assert {
    condition = (
      aws_eks_addon.vpc_cni[0].addon_name == "vpc-cni" &&
      aws_eks_addon.vpc_cni[0].cluster_name == aws_eks_cluster.main.name &&
      aws_eks_addon.vpc_cni[0].resolve_conflicts_on_create == "NONE" &&
      aws_eks_addon.vpc_cni[0].resolve_conflicts_on_update == "PRESERVE" &&
      aws_eks_addon.vpc_cni[0].preserve &&
      jsondecode(aws_eks_addon.vpc_cni[0].configuration_values).enableNetworkPolicy == "true"
    )
    error_message = "Enabling workspaces must enable VPC CNI NetworkPolicy enforcement without overwriting custom config or tearing down CNI."
  }
}
