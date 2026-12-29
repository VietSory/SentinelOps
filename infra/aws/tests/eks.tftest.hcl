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

run "default_eks_136_without_implicit_upgrade_policy" {
  command = plan
  assert {
    condition = (
      aws_eks_cluster.main.version == "1.36" &&
      length(aws_eks_cluster.main.upgrade_policy) == 0
    )
    error_message = "Default EKS version must be 1.36 and upgrade_policy must remain unset unless explicitly opted in."
  }
}

run "demo_standard_support_policy" {
  command = plan
  variables {
    cluster_support_type = "STANDARD"
  }
  assert {
    condition = (
      aws_eks_cluster.main.version == "1.36" &&
      one(aws_eks_cluster.main.upgrade_policy).support_type == "STANDARD"
    )
    error_message = "Explicit STANDARD support type must configure upgrade_policy support_type = STANDARD on EKS 1.36."
  }
}

run "explicit_extended_support_policy" {
  command = plan
  variables {
    cluster_support_type = "EXTENDED"
  }
  assert {
    condition     = one(aws_eks_cluster.main.upgrade_policy).support_type == "EXTENDED"
    error_message = "Explicit EXTENDED support type must configure upgrade_policy support_type = EXTENDED."
  }
}

run "invalid_support_type_rejected" {
  command = plan
  variables {
    cluster_support_type = "AUTO"
  }
  expect_failures = [var.cluster_support_type]
}
