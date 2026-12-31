"""Guards for the AWS baseline description. No terraform binary or AWS needed.

Each test mutates a copy of the real configuration and asserts the corresponding
guard rejects it. A guard that cannot fail would not be a guard.
"""
from __future__ import annotations

from pathlib import Path
import shutil

import pytest

from scripts.check_aws_iac import (
    ROOT, assert_bounded_retention, assert_edge, assert_eks_lifecycle, assert_grants_no_authority,
    assert_no_overbroad_identity, assert_ebs_csi_scoped, assert_no_static_credentials,
    assert_operator_identity, assert_private_by_default,
    _assignments, _blocks, _direct_assignments, normalize, policy_documents, resources)

BLOCKS = resources()
DOCUMENTS = policy_documents()


@pytest.fixture
def copied(tmp_path):
    destination = tmp_path/'aws'
    destination.mkdir()
    for path in ROOT.glob('*.tf'):
        shutil.copy(path, destination/path.name)
    return destination


def mutate(key, old, new, blocks=None):
    """Return the real block set with one requirement broken."""
    changed = dict(blocks or BLOCKS)
    body = changed[key]['body']
    assert old in body, 'fixture drifted from the configuration: '+old
    changed[key] = {**changed[key], 'body': body.replace(old, new)}
    return changed


def test_real_configuration_satisfies_every_guard():
    checks = (assert_private_by_default(BLOCKS) + assert_bounded_retention(BLOCKS)
              + assert_no_overbroad_identity(BLOCKS, DOCUMENTS) + assert_no_static_credentials()
              + assert_operator_identity(BLOCKS) + assert_grants_no_authority() + assert_ebs_csi_scoped(BLOCKS, DOCUMENTS))
    assert len(checks) == 16


def test_expected_surface_is_described():
    """A silently shrinking configuration would pass vacuous guards."""
    for key in ('aws_eks_cluster.main', 'aws_eks_node_group.main', 'aws_db_instance.control',
                'aws_s3_bucket.artifacts', 'aws_kms_key.main', 'aws_iam_openid_connect_provider.cluster',
                'aws_budgets_budget.monthly', 'aws_flow_log.vpc', 'aws_vpc_endpoint.s3',
                'aws_ecr_repository.images', 'aws_ecr_lifecycle_policy.images'):
        assert key in BLOCKS, 'missing described resource: '+key
    for role in ('telemetry_reader', 'data_worker', 'explanation', 'controller', 'api'):
        assert 'aws_iam_role.'+role in BLOCKS
        assert role in DOCUMENTS


def test_public_database_is_rejected():
    with pytest.raises(ValueError, match='publicly accessible'):
        assert_private_by_default(mutate('aws_db_instance.control',
                                         'publicly_accessible = false', 'publicly_accessible = true'))


def test_unencrypted_database_is_rejected():
    with pytest.raises(ValueError, match='encrypted at rest'):
        assert_private_by_default(mutate('aws_db_instance.control',
                                         'storage_encrypted = true', 'storage_encrypted = false'))


def test_skipping_the_final_snapshot_is_rejected():
    """Teardown must not silently discard IER revisions and audit history."""
    with pytest.raises(ValueError, match='final snapshot'):
        assert_private_by_default(mutate('aws_db_instance.control',
                                         'skip_final_snapshot = var.database_skip_final_snapshot',
                                         'skip_final_snapshot = true'))


def test_private_cluster_endpoint_cannot_be_disabled():
    with pytest.raises(ValueError, match='private access'):
        assert_private_by_default(mutate('aws_eks_cluster.main',
                                         'endpoint_private_access = true', 'endpoint_private_access = false'))


def test_hardcoded_public_cluster_endpoint_is_rejected():
    """Public access must stay driven by the validated variable, not pinned true."""
    with pytest.raises(ValueError, match='explicit variable'):
        assert_private_by_default(mutate('aws_eks_cluster.main',
                                         'endpoint_public_access = var.cluster_public_access',
                                         'endpoint_public_access = true'))


def test_public_bucket_access_is_rejected():
    with pytest.raises(ValueError, match='public access'):
        assert_private_by_default(mutate('aws_s3_bucket_public_access_block.artifacts',
                                         'block_public_policy = true', 'block_public_policy = false'))


def test_public_ip_on_launch_is_rejected():
    with pytest.raises(ValueError, match='public addresses'):
        assert_private_by_default(mutate('aws_subnet.private',
                                         'map_public_ip_on_launch = false', 'map_public_ip_on_launch = true'))


def test_unbounded_log_retention_is_rejected():
    with pytest.raises(ValueError, match='bounded retention'):
        assert_bounded_retention(mutate('aws_cloudwatch_log_group.workloads',
                                        'retention_in_days = var.log_retention_days', 'retention_in_days = 0'))


def test_administrator_policy_attachment_is_rejected():
    blocks = mutate('aws_iam_role_policy_attachment.node_worker',
                    'AmazonEKSWorkerNodePolicy', 'AdministratorAccess')
    with pytest.raises(ValueError, match='over-broad managed policy'):
        assert_no_overbroad_identity(blocks, DOCUMENTS)


@pytest.mark.parametrize('action', ['iam:CreateRole', 'eks:*', 's3:DeleteBucket'])
def test_forbidden_workload_action_is_rejected(action):
    documents = dict(DOCUMENTS)
    body = documents['data_worker']['body']
    documents['data_worker'] = {**documents['data_worker'],
                                'body': body.replace('"s3:GetObject"', '"'+action+'"')}
    with pytest.raises(ValueError, match='forbidden action'):
        assert_no_overbroad_identity(BLOCKS, documents)


def test_wildcard_action_list_is_rejected():
    documents = dict(DOCUMENTS)
    body = documents['api']['body']
    documents['api'] = {**documents['api'], 'body': body.replace('actions = ["kms:Decrypt"]', 'actions = ["*"]')}
    with pytest.raises(ValueError, match='wildcard action list'):
        assert_no_overbroad_identity(BLOCKS, documents)


def test_controller_gaining_aws_mutation_is_rejected():
    """Rollback authority is Kubernetes RBAC; an AWS credential must not grant it."""
    documents = dict(DOCUMENTS)
    body = documents['controller']['body']
    documents['controller'] = {**documents['controller'],
                               'body': body.replace('"s3:GetObject"', '"s3:PutObject"')}
    with pytest.raises(ValueError, match='no AWS mutation authority'):
        assert_no_overbroad_identity(BLOCKS, documents)


def test_unbounded_bedrock_grant_is_rejected():
    documents = dict(DOCUMENTS)
    body = documents['explanation']['body']
    documents['explanation'] = {**documents['explanation'],
                                'body': body.replace('foundation-model/${id}', 'foundation-model/*')}
    with pytest.raises(ValueError, match='explicitly named models'):
        assert_no_overbroad_identity(BLOCKS, documents)


def test_bedrock_invoke_is_absent_until_models_are_named():
    """Both explicit resource allowlists default empty; neither grants invoke."""
    variables = normalize((ROOT/'variables.tf').read_text())
    for name in ('bedrock_model_ids', 'bedrock_resource_arns'):
        assert f'variable "{name}"' in variables
        block = variables.split(f'variable "{name}"')[1].split('\nvariable ')[0]
        assert 'default = []' in block
    policy = BLOCKS['aws_iam_role_policy.explanation']['body']
    allowlist_count = 'length(var.bedrock_model_ids) + length(var.bedrock_resource_arns)'
    assert f'count = {allowlist_count} > 0 ? 1 : 0' in policy
    assert f'for_each = {allowlist_count} > 0 ? [1] : []' in DOCUMENTS['explanation']['body']


def test_irsa_trust_is_scoped_to_one_service_account():
    trust = DOCUMENTS['irsa']['body']
    assert 'system:serviceaccount:${local.namespace}:${each.key}' in trust
    assert 'sts.amazonaws.com' in trust
    assert 'AssumeRoleWithWebIdentity' in trust
    # A wildcard subject would let any pod assume any workload role.
    assert '*' not in trust.split(':sub')[1].split(']')[0]


def test_static_access_key_is_rejected(copied):
    (copied/'leak.tf').write_text('# aws_secret_access_key = "nope"\n')
    with pytest.raises(ValueError, match='static credential'):
        assert_no_static_credentials(copied)


def test_inline_database_password_is_rejected(copied):
    text = (copied/'storage.tf').read_text()
    (copied/'storage.tf').write_text(text.replace('username = "control_bootstrap"',
                                                  'username = "control_bootstrap"\n  password = "hunter2"'))
    with pytest.raises(ValueError, match='static credential'):
        assert_no_static_credentials(copied)


def test_terraform_managed_password_is_required(copied):
    text = (copied/'storage.tf').read_text()
    (copied/'storage.tf').write_text(text.replace('manage_master_user_password   = true',
                                                  'manage_master_user_password   = false'))
    with pytest.raises(ValueError, match='held by AWS'):
        assert_no_static_credentials(copied)


def test_state_backend_block_is_rejected(copied):
    text = (copied/'versions.tf').read_text()
    (copied/'versions.tf').write_text(text.replace('terraform {',
                                                   'terraform {\n  backend "s3" {\n    bucket = "x"\n  }', 1))
    with pytest.raises(ValueError, match='state backend'):
        assert_grants_no_authority(copied)


def test_a_comment_mentioning_backend_is_allowed(copied):
    """The real versions.tf documents `-backend=false`; that must not trip the guard."""
    assert 'backend' in (copied/'versions.tf').read_text()
    assert assert_grants_no_authority(copied)


@pytest.mark.parametrize('name', ['model_activation_allowed', 'remediation_approval'])
def test_claiming_authority_in_outputs_is_rejected(copied, name):
    text = (copied/'outputs.tf').read_text()
    block = text.split('output "'+name+'"')[1].split('\n}')[0]
    (copied/'outputs.tf').write_text(text.replace(block, block.replace('false', 'true')))
    with pytest.raises(ValueError, match=name+' must be false'):
        assert_grants_no_authority(copied)


def test_tfvars_example_is_tracked_but_real_tfvars_are_not():
    assert (ROOT/'terraform.tfvars.example').is_file()
    ignore = (Path(ROOT).parents[1]/'.gitignore').read_text()
    assert '*.tfvars' in ignore and '!*.tfvars.example' in ignore
    assert '.terraform/' in ignore and '*.tfstate' in ignore


def test_provider_lock_is_committed():
    """The lock file pins provider hashes; it is a supply-chain control."""
    assert (ROOT/'.terraform.lock.hcl').is_file()
    assert 'hashicorp/aws' in (ROOT/'.terraform.lock.hcl').read_text()


@pytest.mark.parametrize(('old', 'new', 'message'), [
    ('image_tag_mutability = "IMMUTABLE"', 'image_tag_mutability = "MUTABLE"', 'immutable'),
    ('scan_on_push = true', 'scan_on_push = false', 'scanned'),
    ('encryption_type = "KMS"', 'encryption_type = "AES256"', 'KMS'),
    ('kms_key = aws_kms_key.main.arn', 'kms_key = var.other_key', 'environment KMS key'),
    ('for_each = local.image_repositories', 'for_each = toset([])', 'declared repositories'),
    # A comment carrying the required text must not hide a weakened setting.
    ('scan_on_push = true', 'scan_on_push = false # scan_on_push = true', 'scanned'),
    ('scan_on_push = true', 'scan_on_push = true\n scan_on_push = false', 'scanned'),
])
def test_weakened_image_registry_is_rejected(old, new, message):
    with pytest.raises(ValueError, match=message):
        assert_private_by_default(mutate('aws_ecr_repository.images', old, new))


@pytest.mark.parametrize(('old', 'new'), [
    ('countNumber = 14', 'countNumber = 1'),
    ('tagStatus = "untagged"', 'tagStatus = "any"'),
])
def test_image_lifecycle_cannot_expire_release_images(old, new):
    with pytest.raises(ValueError, match='untagged'):
        assert_private_by_default(mutate('aws_ecr_lifecycle_policy.images', old, new))


def test_changed_repository_set_is_rejected(copied, monkeypatch):
    import scripts.check_aws_iac as iac
    path = copied/'ecr.tf'
    path.write_text(path.read_text().replace('toset(["application", "control-plane"])', 'toset(["application"])'))
    monkeypatch.setattr(iac, 'ROOT', copied)
    with pytest.raises(ValueError, match='declared repositories'):
        assert_private_by_default(iac.resources())


def test_image_registry_resource_policy_is_rejected():
    blocks = {**BLOCKS, 'aws_ecr_repository_policy.images': {'body': 'policy = "{}"'}}
    with pytest.raises(ValueError, match='resource policy'):
        assert_private_by_default(blocks)


@pytest.mark.parametrize(('old', 'new'), [
    ('for_each = aws_ecr_repository.images', 'for_each = {}'),
    ('repository = each.value.name', 'repository = "unreviewed-repository"'),
    ('countType = "sinceImagePushed"', 'countType = "imageCountMoreThan"'),
    ('countUnit = "days"', 'countUnit = "hours"'),
    ('action = { type = "expire" }', 'action = { type = "archive" }'),
])
def test_lifecycle_binding_and_fourteen_day_expiry_are_enforced(old, new):
    with pytest.raises(ValueError, match='untagged'):
        assert_private_by_default(mutate('aws_ecr_lifecycle_policy.images', old, new))


@pytest.mark.parametrize('kind', ['aws_ecr_repository', 'aws_ecr_public_repository', 'aws_ecr_lifecycle_policy'])
def test_extra_registry_resources_cannot_escape_the_reviewed_surface(kind):
    blocks = {**BLOCKS, kind + '.unreviewed': {'body': 'name = "unreviewed"'}}
    with pytest.raises(ValueError, match='declared'):
        assert_private_by_default(blocks)


@pytest.mark.parametrize('key', [
    'aws_cognito_user_pool.operators', 'aws_cognito_resource_server.operator_api',
    'aws_cognito_user_pool_client.operator', 'aws_cognito_user_pool_domain.operator',
])
def test_operator_identity_resources_cannot_escape_disabled_gate(key):
    with pytest.raises(ValueError, match='must be gated'):
        assert_operator_identity(mutate(key, 'count = var.operator_identity_enabled ? 1 : 0', 'count = 1'))


def test_operator_identity_cannot_be_enabled_by_default(copied, monkeypatch):
    import scripts.check_aws_iac as iac
    path = copied/'operator_identity.tf'
    path.write_text(path.read_text().replace('default     = false', 'default     = true'))
    monkeypatch.setattr(iac, 'ROOT', copied)
    with pytest.raises(ValueError, match='disabled by default'):
        assert_operator_identity(iac.resources())


@pytest.mark.parametrize('key', [
    'aws_cognito_user_pool_client.producer', 'aws_cognito_user.operator',
    'aws_cognito_user_group.operators', 'aws_cognito_identity_pool.application',
])
def test_operator_identity_rejects_producer_clients_and_enrolled_users(key):
    blocks = {**BLOCKS, key: {'body': 'count = var.operator_identity_enabled ? 1 : 0'}}
    with pytest.raises(ValueError, match='no producer client or enrolled user'):
        assert_operator_identity(blocks)


@pytest.mark.parametrize(('old', 'new'), [
    ('generate_secret = false', 'generate_secret = true'),
    ('generate_secret = false', 'generate_secret = true # generate_secret = false'),
    ('allowed_oauth_flows = ["code"]', 'allowed_oauth_flows = ["client_credentials"]'),
    ('allowed_oauth_scopes = concat(',
     'allowed_oauth_scopes = ["openid", "sentinelops/ingest"] #'),
])
def test_operator_identity_rejects_secrets_and_producer_flows(old, new):
    with pytest.raises(ValueError, match='no client secret or producer flow'):
        assert_operator_identity(mutate('aws_cognito_user_pool_client.operator', old, new))


@pytest.mark.parametrize('scopes', [
    '["openid", "sentinelops/incidents.read"]',
    '["openid", "sentinelops/remediation.approve"]',
    '["sentinelops/incidents.read", "sentinelops/remediation.approve"]',
    '["openid", "sentinelops/incidents.read", "sentinelops/remediation.approve", "sentinelops/incidents.write"]',
    '["openid", "sentinelops/incidents.read", "sentinelops/remediation.approve", "sentinelops/remediation.dispatch"]',
])
def test_operator_client_requires_exact_read_and_approval_scopes(scopes):
    with pytest.raises(ValueError, match='exactly openid/read/proposal-approval scopes'):
        assert_operator_identity(mutate(
            'aws_cognito_user_pool_client.operator',
            'concat(\n ["openid", "sentinelops/incidents.read", "sentinelops/remediation.approve"],\n var.workspaces_enabled ? ["sentinelops/admin.write"] : [],\n )',
            scopes))


@pytest.mark.parametrize(('old', 'new'), [
    ('identifier = "sentinelops"', 'identifier = "other-api"'),
    ('scope_name = "remediation.approve"', 'scope_name = "remediation.dispatch"'),
    ('scope_name = "remediation.approve"', 'scope_name = "incidents.read"'),
    ('scope_name = "incidents.read"', 'scope_name = "incidents.write"'),
    ('all executor guards still apply', 'bypass executor guards'),
])
def test_operator_resource_server_rejects_changed_scope_contract(old, new):
    with pytest.raises(ValueError, match='exactly incidents.read and remediation.approve'):
        assert_operator_identity(mutate('aws_cognito_resource_server.operator_api', old, new))


@pytest.mark.parametrize('change', ['missing', 'extra', 'dynamic'])
def test_operator_resource_server_rejects_missing_or_extra_scopes(change):
    from scripts.check_aws_iac import _child_blocks

    key = 'aws_cognito_resource_server.operator_api'
    body = BLOCKS[key]['body']
    scope = next(scope for scope in _child_blocks(body, 'scope') if 'remediation.approve' in scope)
    if change == 'missing':
        altered = body.replace('scope {'+scope+'}', '')
    elif change == 'extra':
        altered = body+'\nscope {\n scope_name = "remediation.dispatch"\n scope_description = "Dispatch arbitrary commands"\n}'
    else:
        altered = body+'\ndynamic "scope" {\n for_each = var.extra_scopes\n content {\n scope_name = scope.value\n }\n}'
    assert altered != body
    with pytest.raises(ValueError, match='exactly incidents.read and remediation.approve'):
        assert_operator_identity({**BLOCKS, key: {**BLOCKS[key], 'body': altered}})


@pytest.mark.parametrize(('old', 'new'), [
    ('generate_secret = false', 'generate_secret = true'),
    ('allowed_oauth_scopes = ["openid", "sentinelops/incidents.read", "sentinelops/admin.write"]',
     'allowed_oauth_scopes = ["openid", "sentinelops/incidents.read", "sentinelops/remediation.approve", "sentinelops/admin.write"]'),
    ('callback_urls = ["https://${aws_cloudfront_distribution.education[0].domain_name}/ui/callback", "https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/callback"]',
     'callback_urls = ["https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/callback"]'),
    ('callback_urls = ["https://${aws_cloudfront_distribution.education[0].domain_name}/ui/callback", "https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/callback"]',
     'callback_urls = ["https://${aws_cloudfront_distribution.education[0].domain_name}/ui/callback", "https://evil.cloudfront.net/ui/callback"]'),
])
def test_education_client_rejects_secret_approval_scope_or_wrong_callback(old, new):
    with pytest.raises(ValueError, match='Education client'):
        assert_operator_identity(mutate('aws_cognito_user_pool_client.education', old, new))


@pytest.mark.parametrize(('resource', 'old', 'new', 'match'), [
    ('aws_cognito_user_pool_client.operator',
     'logout_urls = var.edge_enabled && var.workspaces_enabled ? ["https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/", "https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/admin/"] : null',
     'logout_urls = var.edge_enabled ? ["https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/", "https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/admin/"] : null',
     'operator logout_urls'),
    ('aws_cognito_user_pool_client.operator',
     '"https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/admin/"',
     '"https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/admin"',
     'operator logout_urls'),
    ('aws_cognito_user_pool_client.education',
     '"https://${aws_cloudfront_distribution.education[0].domain_name}/ui/"',
     '"https://${aws_cloudfront_distribution.education[0].domain_name}/ui"',
     'Education client'),
    ('aws_cognito_user_pool_client.education',
     '"https://${aws_cloudfront_distribution.education[0].domain_name}/ui/admin/"',
     '"https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/admin/"',
     'Education client'),
    ('aws_cognito_user_pool_client.education',
     '"https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/admin/"',
     '"https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/admin"',
     'Education client'),
    ('aws_cognito_user_pool_client.education',
     ', "https://${aws_cloudfront_distribution.edge[0].domain_name}/ui/"',
     '',
     'Education client'),
    ('aws_cognito_user_pool_client.grafana',
     'default_redirect_uri = "https://${aws_cloudfront_distribution.edge[0].domain_name}/grafana/login/generic_oauth"',
     'default_redirect_uri = "https://${aws_cloudfront_distribution.edge[0].domain_name}/grafana/login/generic_oauth"\n logout_urls = ["https://${aws_cloudfront_distribution.edge[0].domain_name}/grafana/"]',
     'Grafana client'),
])
def test_logout_urls_restricted_to_own_ui_roots_and_workspaces(resource, old, new, match):
    with pytest.raises(ValueError, match=match):
        assert_operator_identity(mutate(resource, old, new))


def test_workspace_groups_reject_extra_group_and_membership():
    with pytest.raises(ValueError, match='four fixed names'):
        assert_operator_identity(mutate('aws_cognito_user_group.workspace', '"education-admins",', '"education-admins",\n "extra-admin",'))
    with pytest.raises(ValueError, match='no producer client or enrolled user'):
        assert_operator_identity({**BLOCKS, 'aws_cognito_user_in_group.bad': {'body': 'username = "x"'}})


def test_workspaces_edge_guards_fail_closed(copied, monkeypatch):
    import scripts.check_aws_iac as iac
    monkeypatch.setattr(iac, 'ROOT', copied)

    # workspaces_enabled must stay default false and require edge + operator_identity.
    vars_path = copied / 'variables.tf'
    orig_vars = vars_path.read_text()
    vars_path.write_text(orig_vars.replace(
        'condition     = !var.workspaces_enabled || (var.edge_enabled && var.operator_identity_enabled)',
        'condition     = true',
    ))
    with pytest.raises(ValueError, match='workspaces_enabled must require'):
        assert_edge(iac.resources())
    vars_path.write_text(orig_vars.replace('default     = 30083', 'default     = 30080'))
    with pytest.raises(ValueError, match='edge_education_node_port'):
        assert_edge(iac.resources())
    vars_path.write_text(orig_vars)

    # Education ALB rules must keep host_header and fallback 403 ahead of shared rules.
    edge_path = copied / 'edge.tf'
    orig_edge = edge_path.read_text()
    edge_path.write_text(orig_edge.replace(
        'values = [aws_cloudfront_distribution.education[0].domain_name]\n    }\n  }\n  condition {\n    path_pattern {\n      values = local.education_paths',
        'values = ["*"]\n    }\n  }\n  condition {\n    path_pattern {\n      values = local.education_paths',
    ))
    with pytest.raises(ValueError, match='Education CloudFront Host'):
        assert_edge(iac.resources())
    edge_path.write_text(orig_edge.replace(
        'target_group_arn = aws_lb_target_group.edge["education"].arn',
        'target_group_arn = aws_lb_target_group.edge["api"].arn',
    ))
    with pytest.raises(ValueError, match='target_group_arn'):
        assert_edge(iac.resources())
    edge_path.write_text(orig_edge.replace(
        'function_arn = aws_cloudfront_function.education_paths[0].arn',
        'function_arn = aws_cloudfront_function.edge_paths[0].arn',
    ))
    with pytest.raises(ValueError, match='HTTPS-only'):
        assert_edge(iac.resources())
    edge_path.write_text(orig_edge.replace(
        'if (/[%\\\\]/.test(uri)',
        'return event.request; if (/[%\\\\]/.test(uri)',
    ))
    with pytest.raises(ValueError, match='edge path function'):
        assert_edge(iac.resources())
    edge_path.write_text(orig_edge)

    # workspace_binding output cannot leak secrets or change null fallback.
    out_path = copied / 'outputs.tf'
    orig_out = out_path.read_text()
    out_path.write_text(orig_out.replace('} : null', '} : {}'))
    with pytest.raises(ValueError, match='only public identifiers'):
        assert_operator_identity(iac.resources())
    out_path.write_text(orig_out)


@pytest.mark.parametrize(('old', 'new', 'message'), [
    ('count = var.edge_enabled && var.workspaces_enabled ? 1 : 0', 'count = 1', 'count'),
    ('priority = 6', 'priority = 1', 'priority'),
    ('priority = 6', 'priority = 10', 'priority'),
    ('target_group_arn = aws_lb_target_group.edge["education"].arn',
     'target_group_arn = aws_lb_target_group.edge["api"].arn', 'target_group_arn'),
    ('values = [aws_cloudfront_distribution.edge[0].domain_name]',
     'values = [aws_cloudfront_distribution.education[0].domain_name]', 'education_workspace_allow'),
    ('values = local.education_workspace_paths', 'values = ["/v1/*"]', 'education_workspace_allow'),
])
def test_education_workspace_allow_rule_guards_fail_closed(old, new, message):
    with pytest.raises(ValueError, match=message):
        assert_edge(mutate('aws_lb_listener_rule.education_workspace_allow', old, new))


def test_education_workspace_paths_cannot_broaden(copied, monkeypatch):
    import scripts.check_aws_iac as iac
    monkeypatch.setattr(iac, 'ROOT', copied)
    edge_path = copied / 'edge.tf'
    edge_path.write_text(edge_path.read_text().replace(
        '"/v1/workspaces/education/v1/operations/*"',
        '"/v1/workspaces/education/*"',
    ))
    with pytest.raises(ValueError, match='education_workspace_paths'):
        assert_edge(iac.resources())


@pytest.mark.parametrize(('old', 'new', 'message'), [
    ('count = var.workspaces_enabled ? 1 : 0', 'count = 1', 'count'),
    ('resolve_conflicts_on_create = "NONE"', 'resolve_conflicts_on_create = "OVERWRITE"', 'resolve_conflicts_on_create'),
    ('resolve_conflicts_on_update = "PRESERVE"', 'resolve_conflicts_on_update = "OVERWRITE"', 'resolve_conflicts_on_update'),
    ('preserve = true', 'preserve = false', 'preserve'),
    ('enableNetworkPolicy = "true"', 'enableNetworkPolicy = "false"', 'NetworkPolicy'),
    ('enableNetworkPolicy = "true"', 'enableNetworkPolicy = true', 'NetworkPolicy'),
])
def test_vpc_cni_network_policy_guard_fails_closed(old, new, message):
    with pytest.raises(ValueError, match=message):
        assert_edge(mutate('aws_eks_addon.vpc_cni', old, new))


@pytest.mark.parametrize('scope', ['sentinelops/incidents.read', 'sentinelops/remediation.approve'])
def test_grafana_client_cannot_acquire_operator_scopes(scope):
    with pytest.raises(ValueError, match='only identity scopes'):
        assert_operator_identity(mutate(
            'aws_cognito_user_pool_client.grafana',
            'allowed_oauth_scopes = ["openid", "email", "profile"]',
            'allowed_oauth_scopes = ["openid", "email", "profile", "'+scope+'"]'))


@pytest.mark.parametrize(('old', 'new'), [
    ('audience       = aws_cognito_user_pool_client.operator[0].id',
     'audience       = aws_cognito_user_pool_client.operator[0].client_secret'),
    ('operator_scope = "sentinelops/incidents.read"',
     'operator_scope = "sentinelops/incidents.read"\n    password = "leak"'),
    ('audience_claim = "client_id"', 'audience_claim = "aud"'),
    ('    approval_scope = "sentinelops/remediation.approve"\n', ''),
    ('approval_scope = "sentinelops/remediation.approve"',
     'approval_scope = "sentinelops/incidents.read"'),
    ('approval_scope = "sentinelops/remediation.approve"',
     'approve_scope = "sentinelops/remediation.approve"'),
    ('  } : null', '  } : {}'),
    ('${aws_cognito_user_pool_domain.operator[0].domain}',
     '${aws_cognito_user_pool_client.operator[0].client_secret}'),
])
def test_operator_identity_binding_rejects_credentials_and_wrong_claims(copied, monkeypatch, old, new):
    import scripts.check_aws_iac as iac
    path = copied/'operator_identity.tf'
    assert old in path.read_text()
    path.write_text(path.read_text().replace(old, new))
    monkeypatch.setattr(iac, 'ROOT', copied)
    with pytest.raises(ValueError, match='only public identifiers'):
        assert_operator_identity(iac.resources())


def test_extra_identity_output_cannot_export_whole_client(copied, monkeypatch):
    import scripts.check_aws_iac as iac
    with (copied/'outputs.tf').open('a') as stream:
        stream.write('\noutput "debug" {\n  value = aws_cognito_user_pool_client.operator\n}\n')
    monkeypatch.setattr(iac, 'ROOT', copied)
    with pytest.raises(ValueError, match='no credentials'):
        assert_operator_identity(iac.resources())


def test_legacy_ebs_csi_policy_is_rejected():
    with pytest.raises(ValueError, match='V2'):
        assert_ebs_csi_scoped(mutate('aws_iam_role_policy_attachment.ebs_csi', 'AmazonEBSCSIDriverPolicyV2',
                                     'service-role/AmazonEBSCSIDriverPolicy'), DOCUMENTS)


@pytest.mark.parametrize('old', ['variable = "aws:SourceArn"', '"pods.eks.amazonaws.com"'])
def test_ebs_csi_trust_must_stay_bound_to_the_cluster(old):
    documents = dict(DOCUMENTS)
    documents['ebs_csi_pod_identity'] = {**documents['ebs_csi_pod_identity'],
                                         'body': documents['ebs_csi_pod_identity']['body'].replace(old, '"x"')}
    with pytest.raises(ValueError, match='trust'):
        assert_ebs_csi_scoped(BLOCKS, documents)


@pytest.mark.parametrize('old,new', [('variable = "kms:ViaService"', 'variable = "kms:Other"'),
                                     ('resources = [aws_kms_key.main.arn]', 'resources = ["*"]')])
def test_ebs_csi_kms_permissions_stay_scoped(old, new):
    documents = dict(DOCUMENTS)
    documents['ebs_csi_kms'] = {**documents['ebs_csi_kms'], 'body': documents['ebs_csi_kms']['body'].replace(old, new)}
    with pytest.raises(ValueError, match='KMS'):
        assert_ebs_csi_scoped(BLOCKS, documents)


@pytest.mark.parametrize('old,new', [
    ('resources = [aws_kms_key.main.arn]', 'resources = [aws_kms_key.main.arn, aws_kms_key.other.arn]'),
    ('values = ["ec2.${var.region}.amazonaws.com"]',
     'values = ["ec2.${var.region}.amazonaws.com", "s3.${var.region}.amazonaws.com"]'),
    ('"kms:DescribeKey"]', '"kms:DescribeKey", "kms:ListKeys"]'),
])
def test_ebs_csi_kms_rejects_extra_key_service_or_action(old, new):
    documents = dict(DOCUMENTS)
    documents['ebs_csi_kms'] = {**documents['ebs_csi_kms'],
                                'body': documents['ebs_csi_kms']['body'].replace(old, new)}
    with pytest.raises(ValueError, match='KMS'):
        assert_ebs_csi_scoped(BLOCKS, documents)


def test_ebs_csi_rejects_an_extra_inline_policy():
    blocks = dict(BLOCKS)
    blocks['aws_iam_role_policy.ebs_csi_extra'] = {
        'kind': 'aws_iam_role_policy',
        'body': ('name = "ebs-csi-extra"\nrole = aws_iam_role.ebs_csi.id\n'
                 'policy = data.aws_iam_policy_document.ebs_csi_kms.json'),
        'file': 'test.tf',
    }
    with pytest.raises(ValueError, match='exactly one inline policy'):
        assert_ebs_csi_scoped(blocks, DOCUMENTS)


def test_ebs_csi_rejects_a_detached_kms_policy():
    blocks = mutate('aws_iam_role_policy.ebs_csi_kms', 'role = aws_iam_role.ebs_csi.id',
                    'role = aws_iam_role.data_worker.id')
    with pytest.raises(ValueError, match='inline policy'):
        assert_ebs_csi_scoped(blocks, DOCUMENTS)


def test_ebs_csi_requires_the_controller_pod_identity_association():
    blocks = mutate('aws_eks_addon.ebs_csi', 'pod_identity_association {', 'association {')
    with pytest.raises(ValueError, match='pod identity association'):
        assert_ebs_csi_scoped(blocks, DOCUMENTS)


def test_assignment_parsers_preserve_comment_markers_inside_urls():
    body = 'endpoint = "https://example.test/a//b#fragment" # an actual comment\n'
    expected = {'endpoint': ['"https://example.test/a//b#fragment"']}
    assert _assignments(body) == expected
    assert _direct_assignments(body) == expected


@pytest.mark.parametrize(('key', 'kind', 'body'), [
    ('aws_iam_role_policy_attachment.ebs_csi_by_id', 'aws_iam_role_policy_attachment',
     'role = aws_iam_role.ebs_csi.id\npolicy_arn = "arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy"'),
    ('aws_iam_role_policy_attachment.ebs_csi_by_literal_name', 'aws_iam_role_policy_attachment',
     'role = "sentinelops-ebs-csi"\npolicy_arn = "arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy"'),
    ('aws_iam_policy_attachment.ebs_csi', 'aws_iam_policy_attachment',
     'roles = [aws_iam_role.ebs_csi.name]\npolicy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"'),
    ('aws_iam_role_policy.ebs_csi_by_name', 'aws_iam_role_policy',
     'name = "extra"\nrole = aws_iam_role.ebs_csi.name\npolicy = "{}"'),
    ('aws_iam_role_policy_attachments_exclusive.ebs_csi', 'aws_iam_role_policy_attachments_exclusive',
     'role_name = aws_iam_role.ebs_csi.name\npolicy_arns = []'),
    ('aws_iam_role_policies_exclusive.ebs_csi', 'aws_iam_role_policies_exclusive',
     'role_name = aws_iam_role.ebs_csi.unique_id\npolicy_names = []'),
    ('aws_eks_pod_identity_association.ebs_csi', 'aws_eks_pod_identity_association',
     'cluster_name = aws_eks_cluster.main.name\nrole_arn = aws_iam_role.ebs_csi.arn'),
])
def test_ebs_csi_role_reference_escapes_are_rejected(key, kind, body):
    blocks = {**BLOCKS, key: {'kind': kind, 'body': body, 'file': 'test.tf'}}
    with pytest.raises(ValueError, match='EBS CSI role'):
        assert_ebs_csi_scoped(blocks, DOCUMENTS)


@pytest.mark.parametrize(('kind', 'body'), [
    ('aws_iam_role_policy_attachment',
     'role = local.storage_role\npolicy_arn = "arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy"'),
    ('aws_iam_policy_attachment', 'roles = [var.extra_role]\npolicy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"'),
    ('aws_iam_role_policies_exclusive', 'role_name = local.storage_role\npolicy_names = []'),
    ('aws_eks_pod_identity_association', 'cluster_name = aws_eks_cluster.main.name\nrole_arn = local.role_arn'),
])
def test_iam_role_bindings_through_locals_or_variables_are_rejected(kind, body):
    blocks = {**BLOCKS, kind + '.indirect': {'kind': kind, 'body': body, 'file': 'test.tf'}}
    with pytest.raises(ValueError, match='name their role directly'):
        assert_ebs_csi_scoped(blocks, DOCUMENTS)


@pytest.mark.parametrize('addition', [
    'managed_policy_arns = ["arn:aws:iam::aws:policy/AdministratorAccess"]',
    'inline_policy {\n  name = "extra"\n  policy = "{}"\n}',
])
def test_ebs_csi_role_rejects_extra_identity_bindings(addition):
    role = BLOCKS['aws_iam_role.ebs_csi']
    blocks = {**BLOCKS, 'aws_iam_role.ebs_csi': {**role, 'body': role['body']+'\n'+addition}}
    with pytest.raises(ValueError, match='role definition'):
        assert_ebs_csi_scoped(blocks, DOCUMENTS)


@pytest.mark.parametrize(('name', 'assignment'), [
    ('ebs_csi_kms', 'source_policy_documents = []'),
    ('ebs_csi_kms', 'override_policy_documents = []'),
    ('ebs_csi_pod_identity', 'version = "2012-10-17"'),
    ('ebs_csi_pod_identity', 'policy_id = "ebs-csi-trust"'),
])
def test_ebs_csi_policy_documents_reject_top_level_assignments(name, assignment):
    documents = dict(DOCUMENTS)
    document = documents[name]
    documents[name] = {**document, 'body': assignment+'\n'+document['body']}
    with pytest.raises(ValueError, match='top-level assignments'):
        assert_ebs_csi_scoped(BLOCKS, documents)


@pytest.mark.parametrize('name', ['ebs_csi_kms', 'ebs_csi_pod_identity'])
def test_ebs_csi_policy_documents_reject_dynamic_blocks(name):
    documents = dict(DOCUMENTS)
    document = documents[name]
    documents[name] = {**document, 'body': document['body']+'\ndynamic "statement" {}'}
    with pytest.raises(ValueError, match='dynamic'):
        assert_ebs_csi_scoped(BLOCKS, documents)


def test_eks_lifecycle_guard_and_demo_example():
    import json
    import re

    assert assert_eks_lifecycle(BLOCKS)
    variables = _blocks(re.compile(r'^variable\s+"([^"]+)"\s*\{', re.MULTILINE))
    with pytest.raises(ValueError, match='1.36'):
        assert_eks_lifecycle(BLOCKS, mutate('kubernetes_version', 'default = "1.36"', 'default = "1.34"', variables))
    with pytest.raises(ValueError, match='var.kubernetes_version'):
        assert_eks_lifecycle(mutate('aws_eks_cluster.main', 'version = var.kubernetes_version', 'version = "1.36"'), variables)
    with pytest.raises(ValueError, match='default to null'):
        assert_eks_lifecycle(BLOCKS, mutate('cluster_support_type', 'default = null', 'default = "STANDARD"', variables))
    with pytest.raises(ValueError, match='validation'):
        assert_eks_lifecycle(BLOCKS, mutate(
            'cluster_support_type', 'contains(["STANDARD", "EXTENDED"], var.cluster_support_type)',
            'contains(["STANDARD", "EXTENDED", "AUTO"], var.cluster_support_type)', variables))
    with pytest.raises(ValueError, match='dynamic'):
        assert_eks_lifecycle(mutate(
            'aws_eks_cluster.main', 'dynamic "upgrade_policy"', 'upgrade_policy'), variables)
    with pytest.raises(ValueError, match='omit the block'):
        assert_eks_lifecycle(mutate(
            'aws_eks_cluster.main', 'var.cluster_support_type =  = null ? [] : [var.cluster_support_type]',
            '["STANDARD"]'), variables)
    with pytest.raises(ValueError, match='support_type'):
        assert_eks_lifecycle(mutate(
            'aws_eks_cluster.main', 'support_type = upgrade_policy.value', 'support_type = "EXTENDED"'), variables)

    demo = json.loads((ROOT.parents[1]/'scripts/aws_demo/demo.tfvars.example.json').read_text())
    assert demo['kubernetes_version'] == '1.36'
    assert demo['cluster_support_type'] == 'STANDARD'
    assert demo['availability_zone_count'] == 2
    assert demo['node_desired_size'] == 2 and demo['node_max_size'] == 2
