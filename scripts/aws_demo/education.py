"""Offline Kubernetes manifests for the isolated Education demo workspace."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

from sentinelops.remediation.domain import image_digest

NAMESPACE = 'sentinelops-education'
IMAGE_KEYS = frozenset({'operator-ui', 'otel-collector', 'prometheus', 'jaeger'})
STORAGE_CLASS = 'sentinelops-gp3-kms'
COURSES_PVC = 'education-courses'
PROMETHEUS_PVC = 'education-prometheus'
DEMO_DIR = Path(__file__).resolve().parents[1] / 'admin_demo'
COMMON_LABELS = {'app.kubernetes.io/part-of': 'sentinelops', 'sentinelops.dev/workspace': 'education'}


def _meta(name: str, **extra_labels: str) -> dict:
    return {'name': name, 'namespace': NAMESPACE, 'labels': {**COMMON_LABELS, **extra_labels}}


def _hardening() -> dict:
    return {
        'allowPrivilegeEscalation': False,
        'readOnlyRootFilesystem': True,
        'capabilities': {'drop': ['ALL']},
    }


def _pod_security(uid: int) -> dict:
    return {
        'runAsNonRoot': True,
        'runAsUser': uid,
        'runAsGroup': uid,
        'fsGroup': uid,
        'seccompProfile': {'type': 'RuntimeDefault'},
    }


def _resources(cpu_req: str, mem_req: str, cpu_lim: str, mem_lim: str) -> dict:
    return {'requests': {'cpu': cpu_req, 'memory': mem_req}, 'limits': {'cpu': cpu_lim, 'memory': mem_lim}}


def _loopback_probe(port: int) -> dict:
    return {
        'exec': {'command': [
            'python', '-c',
            f"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{port}/_demo/health', timeout=2).read()",
        ]},
        'periodSeconds': 10,
        'timeoutSeconds': 3,
        'failureThreshold': 3,
    }


def _service(name: str, ports: list[tuple[str, int]]) -> dict:
    return {
        'apiVersion': 'v1',
        'kind': 'Service',
        'metadata': _meta(name, app=name),
        'spec': {
            'type': 'ClusterIP',
            'selector': {'app': name},
            'ports': [{'name': pname, 'port': port, 'protocol': 'TCP', 'targetPort': port} for pname, port in ports],
        },
    }


def _network_policy(name: str, ports: list[tuple[str, int]]) -> dict:
    return {
        'apiVersion': 'networking.k8s.io/v1',
        'kind': 'NetworkPolicy',
        'metadata': _meta(f'{name}-ingress', app=name),
        'spec': {
            'podSelector': {'matchLabels': {'app': name}},
            'policyTypes': ['Ingress'],
            'ingress': [{
                'from': [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': NAMESPACE}}}],
                'ports': [{'protocol': 'TCP', 'port': port} for _, port in ports],
            }],
        },
    }


def _deployment(name: str, containers: list[dict], *, uid: int, volumes: list[dict] = (),
                annotations: dict[str, str] | None = None, strategy: str = 'RollingUpdate') -> dict:
    spec_strategy = (
        {'type': 'Recreate'}
        if strategy == 'Recreate'
        else {'type': 'RollingUpdate', 'rollingUpdate': {'maxSurge': 0, 'maxUnavailable': 1}}
    )
    meta = {'labels': {**COMMON_LABELS, 'app': name}}
    if annotations:
        meta['annotations'] = dict(annotations)
    return {
        'apiVersion': 'apps/v1',
        'kind': 'Deployment',
        'metadata': _meta(name, app=name),
        'spec': {
            'replicas': 1,
            'strategy': spec_strategy,
            'selector': {'matchLabels': {'app': name}},
            'template': {
                'metadata': meta,
                'spec': {
                    'automountServiceAccountToken': False,
                    'securityContext': _pod_security(uid),
                    'containers': containers,
                    'volumes': list(volumes),
                },
            },
        },
    }


def _sha256(data: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode('utf-8')).hexdigest()


def render(images: dict[str, str]) -> list[dict]:
    """Render hardened Education workload and isolated telemetry manifests."""
    if not isinstance(images, dict) or set(images) != IMAGE_KEYS:
        raise ValueError('images requires exactly: ' + ', '.join(sorted(IMAGE_KEYS)))
    for value in images.values():
        image_digest(value)

    scripts_data = {
        filename: (DEMO_DIR / filename).read_text(encoding='utf-8')
        for filename in ('__init__.py', 'otel.py', 'student_api.py')
    }
    jaeger_cfg = yaml.safe_dump({
        'extensions': {
            'jaeger_storage': {'backends': {'local': {'memory': {'max_traces': 1000}}}},
            'jaeger_query': {
                'storage': {'traces': 'local'},
                'http': {'endpoint': '0.0.0.0:16686'},
                'grpc': {'endpoint': '127.0.0.1:16685'},
            },
        },
        'receivers': {'otlp': {'protocols': {'grpc': {'endpoint': '0.0.0.0:4317'}}}},
        'exporters': {'jaeger_storage_exporter': {'trace_storage': 'local'}},
        'service': {
            'telemetry': {'metrics': {'level': 'none'}},
            'extensions': ['jaeger_storage', 'jaeger_query'],
            'pipelines': {'traces': {'receivers': ['otlp'], 'exporters': ['jaeger_storage_exporter']}},
        },
    }, sort_keys=False)
    otel_cfg = yaml.safe_dump({
        'receivers': {'otlp': {'protocols': {'http': {'endpoint': '0.0.0.0:4318'}}}},
        'processors': {'batch': {'timeout': '2s'}},
        'exporters': {
            'prometheus': {'endpoint': '0.0.0.0:8889'},
            'otlp': {'endpoint': 'jaeger:4317', 'tls': {'insecure': True}},
        },
        'service': {
            'telemetry': {'metrics': {'level': 'none'}},
            'pipelines': {
                'traces': {'receivers': ['otlp'], 'processors': ['batch'], 'exporters': ['otlp']},
                'metrics': {'receivers': ['otlp'], 'processors': [], 'exporters': ['prometheus']},
            },
        },
    }, sort_keys=False)
    prom_cfg = yaml.safe_dump({
        'global': {'scrape_interval': '5s'},
        'scrape_configs': [{
            'job_name': 'otel-collector',
            'honor_labels': True,
            'static_configs': [{'targets': ['otel-collector:8889']}],
        }],
    }, sort_keys=False)

    def configmap(name: str, data: dict[str, str]) -> dict:
        return {'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': _meta(name), 'data': data}

    student_env = [
        {'name': 'PYTHONPATH', 'value': '/app'},
        {'name': 'PYTHONDONTWRITEBYTECODE', 'value': '1'},
        {'name': 'OTEL_EXPORTER_OTLP_ENDPOINT', 'value': 'http://otel-collector:4318'},
    ]

    def academic_container(name: str, port_name: str, port: int, extra_args: list[str], extra_mounts: list[dict] = ()) -> dict:
        return {
            'name': name,
            'image': images['operator-ui'],
            'imagePullPolicy': 'IfNotPresent',
            'command': ['python', '-u', '-m', 'scripts.admin_demo.student_api',
                        '--service', name, '--host', '127.0.0.1', '--port', str(port), *extra_args],
            'env': list(student_env),
            'ports': [{'name': port_name, 'containerPort': port}],
            'readinessProbe': _loopback_probe(port),
            'livenessProbe': _loopback_probe(port),
            'resources': _resources('25m', '64Mi', '250m', '256Mi'),
            'securityContext': _hardening(),
            'volumeMounts': [
                {'name': 'scripts', 'mountPath': '/app/scripts/admin_demo', 'readOnly': True},
                {'name': 'tmp', 'mountPath': '/tmp'},
                *extra_mounts,
            ],
        }

    traffic = {'traffic.py': Path(__file__).with_name('education_traffic.py').read_text(encoding='utf-8')}
    student_containers = [
        academic_container('course-service', 'course-http', 8103, ['--database', '/data/courses.db'],
                           [{'name': 'courses', 'mountPath': '/data'}]),
        academic_container('grade-service', 'grade-http', 8102, []),
        academic_container('tuition-service', 'tuition-http', 8104, ['--course-port', '8103']),
        academic_container('student-api', 'student-http', 8101, ['--course-port', '8103', '--grade-port', '8102']),
        {
            'name': 'education-traffic',
            'image': images['operator-ui'],
            'imagePullPolicy': 'IfNotPresent',
            'command': ['python', '-B', '-u', '/driver/traffic.py'],
            'resources': _resources('10m', '32Mi', '100m', '64Mi'),
            'securityContext': _hardening(),
            'volumeMounts': [{'name': 'traffic', 'mountPath': '/driver', 'readOnly': True}],
        },
    ]
    jaeger_ports = [('http', 16686), ('otlp-grpc', 4317)]
    otel_ports = [('otlp-http', 4318), ('metrics', 8889)]
    prom_ports = [('http', 9090)]

    return [
        {'apiVersion': 'v1', 'kind': 'Namespace',
         'metadata': {'name': NAMESPACE, 'labels': COMMON_LABELS}},
        {'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim',
         'metadata': _meta(COURSES_PVC, app='course-service'),
         'spec': {
             'accessModes': ['ReadWriteOnce'],
             'storageClassName': STORAGE_CLASS,
             'resources': {'requests': {'storage': '1Gi'}},
         }},
        {'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim',
         'metadata': _meta(PROMETHEUS_PVC, app='prometheus'),
         'spec': {
             'accessModes': ['ReadWriteOnce'],
             'storageClassName': STORAGE_CLASS,
             'resources': {'requests': {'storage': '2Gi'}},
         }},
        configmap('education-scripts', scripts_data),
        configmap('education-traffic', traffic),
        configmap('education-jaeger-config', {'config.yaml': jaeger_cfg}),
        configmap('education-otel-config', {'config.yaml': otel_cfg}),
        configmap('education-prometheus-config', {'prometheus.yml': prom_cfg}),
        _deployment(
            'jaeger',
            [{
                'name': 'jaeger',
                'image': images['jaeger'],
                'imagePullPolicy': 'IfNotPresent',
                'args': ['--config=/etc/jaeger/config.yaml'],
                'env': [{'name': 'GOMEMLIMIT', 'value': '768MiB'},
                        {'name': 'OTEL_TRACES_EXPORTER', 'value': 'none'}],
                'ports': [{'name': 'query', 'containerPort': 16686}, {'name': 'otlp-grpc', 'containerPort': 4317}],
                'readinessProbe': {'httpGet': {'path': '/api/v3/services', 'port': 16686}, 'periodSeconds': 5},
                'livenessProbe': {'tcpSocket': {'port': 16686}, 'periodSeconds': 10},
                'resources': _resources('100m', '256Mi', '500m', '1024Mi'),
                'securityContext': _hardening(),
                'volumeMounts': [{'name': 'config', 'mountPath': '/etc/jaeger', 'readOnly': True}],
            }],
            uid=10001,
            volumes=[{'name': 'config', 'configMap': {'name': 'education-jaeger-config'}}],
            annotations={'sentinelops.io/config-sha256': _sha256({'config.yaml': jaeger_cfg})},
        ),
        _service('jaeger', jaeger_ports),
        _network_policy('jaeger', jaeger_ports),
        _deployment(
            'otel-collector',
            [{
                'name': 'otel-collector',
                'image': images['otel-collector'],
                'imagePullPolicy': 'IfNotPresent',
                'args': ['--config=/etc/otelcol/config.yaml'],
                'env': [{'name': 'GOMEMLIMIT', 'value': '512MiB'}],
                'ports': [{'name': 'otlp-http', 'containerPort': 4318}, {'name': 'metrics', 'containerPort': 8889}],
                'readinessProbe': {'httpGet': {'path': '/metrics', 'port': 8889}, 'periodSeconds': 5},
                'livenessProbe': {'httpGet': {'path': '/metrics', 'port': 8889}, 'periodSeconds': 10},
                'resources': _resources('100m', '128Mi', '500m', '768Mi'),
                'securityContext': _hardening(),
                'volumeMounts': [{'name': 'config', 'mountPath': '/etc/otelcol', 'readOnly': True}],
            }],
            uid=10001,
            volumes=[{'name': 'config', 'configMap': {'name': 'education-otel-config'}}],
            annotations={'sentinelops.io/config-sha256': _sha256({'config.yaml': otel_cfg})},
        ),
        _service('otel-collector', otel_ports),
        _network_policy('otel-collector', otel_ports),
        _deployment(
            'prometheus',
            [{
                'name': 'prometheus',
                'image': images['prometheus'],
                'imagePullPolicy': 'IfNotPresent',
                'command': ['/bin/prometheus', '--config.file=/etc/prometheus/prometheus.yml',
                            '--storage.tsdb.path=/prometheus', '--storage.tsdb.retention.time=1d',
                            '--storage.tsdb.retention.size=1GB'],
                'ports': [{'name': 'http', 'containerPort': 9090}],
                'readinessProbe': {'httpGet': {'path': '/-/ready', 'port': 9090}, 'periodSeconds': 5},
                'livenessProbe': {'httpGet': {'path': '/-/healthy', 'port': 9090}, 'periodSeconds': 10},
                'resources': _resources('100m', '256Mi', '500m', '1024Mi'),
                'securityContext': _hardening(),
                'volumeMounts': [{'name': 'config', 'mountPath': '/etc/prometheus', 'readOnly': True},
                                 {'name': 'data', 'mountPath': '/prometheus'}],
            }],
            uid=65534,
            strategy='Recreate',
            volumes=[{'name': 'config', 'configMap': {'name': 'education-prometheus-config'}},
                     {'name': 'data', 'persistentVolumeClaim': {'claimName': PROMETHEUS_PVC}}],
            annotations={'sentinelops.io/config-sha256': _sha256({'prometheus.yml': prom_cfg})},
        ),
        _service('prometheus', prom_ports),
        _network_policy('prometheus', prom_ports),
        _deployment(
            'student-api',
            student_containers,
            uid=10001,
            strategy='Recreate',
            volumes=[
                {'name': 'traffic', 'configMap': {'name': 'education-traffic'}},
                {'name': 'scripts', 'configMap': {'name': 'education-scripts'}},
                {'name': 'courses', 'persistentVolumeClaim': {'claimName': COURSES_PVC}},
                {'name': 'tmp', 'emptyDir': {'sizeLimit': '32Mi'}},
            ],
            annotations={
                'sentinelops.io/config-sha256': _sha256(scripts_data),
                'sentinelops.io/traffic-sha256': _sha256(traffic),
                'sentinelops.io/access': 'port-forward-only',
            },
        ),
    ]


def attach_workspaces(tf: dict, images: dict, api_docs: list, worker_docs: list) -> list[dict]:
    """Bind the two OIDC applications without sharing a Secret, PVC or service account."""
    from sentinelops.eks_workspace import workspace_origins
    from sentinelops.oidc import OidcConfig

    binding = tf['workspace_binding']
    if not isinstance(binding, dict):
        raise ValueError('Invalid Terraform workspace binding')
    shop, school = tf['edge_domain'], binding.get('education_domain')
    workspace_origins(shop, school)
    port = binding.get('education_node_port')
    if (type(port) is not int or not 30000 <= port <= 32767
            or port in (tf['edge_api_node_port'], binding.get('grafana_node_port'))):
        raise ValueError('Education requires a distinct NodePort')
    config = api_docs[0]['data']
    audience = binding.get('education_audience')
    if audience == config['SENTINELOPS_OIDC_AUDIENCE']:
        raise ValueError('Education requires its own Cognito client')
    OidcConfig(issuer=config['SENTINELOPS_OIDC_ISSUER'], audience=audience,
               jwks_url=config['SENTINELOPS_OIDC_JWKS_URL'], audience_claim=config['SENTINELOPS_OIDC_AUDIENCE_CLAIM'],
               login_domain=config['SENTINELOPS_OIDC_LOGIN_DOMAIN'])

    def workspace_env(key):
        return [{'name': 'SENTINELOPS_WORKSPACE_ID', 'value': key},
                {'name': 'SENTINELOPS_REGISTRY_METRICS', 'value': '1'},
                {'name': 'SENTINELOPS_ECOMMERCE_DOMAIN', 'value': shop},
                {'name': 'SENTINELOPS_EDUCATION_DOMAIN', 'value': school}]

    def claim(key, namespace):
        return {'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim',
                'metadata': {'name': key + '-workspace', 'namespace': namespace,
                             'labels': {'app.kubernetes.io/part-of': 'sentinelops', 'sentinelops.dev/workspace': key}},
                'spec': {'accessModes': ['ReadWriteOnce'], 'storageClassName': STORAGE_CLASS,
                         'resources': {'requests': {'storage': '1Gi'}}}}

    controller = next(d for d in worker_docs if d['kind'] == 'Deployment'
                      and d['metadata']['name'] == 'remediation-controller')
    pod = controller['spec']['template']['spec']
    shop_ui = next(c for c in pod['containers'] if c['name'] == 'operator-ui')
    # envFrom alone does not roll the controller when its OAuth client changes.
    annotations = controller['spec']['template']['metadata']['annotations']
    annotations['sentinelops.io/workspace-config-sha256'] = _sha256(config)
    shop_ui['env'].extend(workspace_env('ecommerce'))
    shop_ui['volumeMounts'].append({'name': 'workspace', 'mountPath': '/workspace'})
    pod['volumes'].append({'name': 'workspace', 'persistentVolumeClaim': {'claimName': 'ecommerce-workspace'}})
    notifier = next((c for c in pod['containers'] if c['name'] == 'notifier'), None)
    if notifier is not None:
        from sentinelops.notifications import TOPIC_ARN

        notifier.setdefault('env', []).append({
            'name': 'SENTINELOPS_NOTIFICATION_POLICY_FILE',
            'value': '/workspace/notification-policy.json',
        })
        notifier.setdefault('volumeMounts', []).append({
            'name': 'workspace',
            'mountPath': '/workspace',
            'readOnly': True,
        })
        nargs = notifier.get('args', ())
        has_topic = any(
            nargs[i] == '--topic-arn' and i + 1 < len(nargs) and bool(TOPIC_ARN.fullmatch(str(nargs[i + 1])))
            for i in range(len(nargs))
        )
        if has_topic:
            shop_ui['env'].append({'name': 'SENTINELOPS_SNS_CONFIGURED', 'value': '1'})

    env = workspace_env('education')
    for name in ('SENTINELOPS_ENV', 'SENTINELOPS_OIDC_ISSUER', 'SENTINELOPS_OIDC_JWKS_URL',
                 'SENTINELOPS_OIDC_LOGIN_DOMAIN', 'SENTINELOPS_OIDC_AUDIENCE_CLAIM'):
        env.append({'name': name, 'value': config[name]})
    env.append({'name': 'SENTINELOPS_OIDC_AUDIENCE', 'value': audience})
    name = 'education-ui'
    health = {'httpGet': {'path': '/health', 'port': 8000}, 'periodSeconds': 10, 'timeoutSeconds': 3}
    ui = {
        'name': name, 'image': images['operator-ui'], 'imagePullPolicy': 'IfNotPresent',
        'command': ['python', '-m', 'uvicorn', 'sentinelops.eks_workspace:create_eks_app', '--factory',
                    '--host', '0.0.0.0', '--port', '8000', '--no-access-log', '--no-proxy-headers'],
        'env': env, 'ports': [{'name': 'http', 'containerPort': 8000}],
        'startupProbe': {**health, 'failureThreshold': 30}, 'readinessProbe': health, 'livenessProbe': health,
        'securityContext': _hardening(), 'resources': _resources('100m', '256Mi', '1', '1Gi'),
        'volumeMounts': [{'name': 'workspace', 'mountPath': '/workspace'}, {'name': 'tmp', 'mountPath': '/tmp'}],
    }
    service = _service(name, [('http', 8000)])
    service['spec']['type'] = 'NodePort'
    service['spec']['ports'][0]['nodePort'] = port
    return [
        claim('ecommerce', controller['metadata']['namespace']),
        claim('education', NAMESPACE),
        *render({key: images[key] for key in IMAGE_KEYS}),
        _deployment(name, [ui], uid=10001, strategy='Recreate',
                    volumes=[{'name': 'workspace', 'persistentVolumeClaim': {'claimName': 'education-workspace'}},
                             {'name': 'tmp', 'emptyDir': {'sizeLimit': '64Mi'}}]),
        service,
    ]


def attach_sites(controller: dict, student: dict) -> list[dict]:
    """Enable the authenticated storefront and student portal on an existing edge."""
    def container(deployment, name):
        return next(c for c in deployment["spec"]["template"]["spec"]["containers"] if c["name"] == name)

    def reference(key):
        return {"name": key, "valueFrom": {"secretKeyRef": {"name": "website-access", "key": key}}}

    ui = container(controller, "operator-ui")
    ui["env"].extend([reference("SITE_CREDENTIAL"), reference("SITE_STUDENT_KEY")])
    container(student, "student-api")["env"].append(reference("SITE_STUDENT_KEY"))
    container(student, "course-service")["env"].append({"name": "SITE_COURSES", "value": "1"})
    student["spec"]["template"]["metadata"]["annotations"]["sentinelops.io/access"] = "private-portal"
    service = _service("student-portal", [("portal", 8105)])
    service["spec"]["selector"] = {"app": "student-api"}
    policy = _network_policy("student-portal", [("portal", 8105)])
    policy["spec"]["podSelector"] = {"matchLabels": {"app": "student-api"}}
    policy["spec"]["ingress"][0]["from"] = [{
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": controller["metadata"]["namespace"]}},
        "podSelector": {"matchLabels": {"app": "remediation-controller"}},
    }]
    return [policy, service]
