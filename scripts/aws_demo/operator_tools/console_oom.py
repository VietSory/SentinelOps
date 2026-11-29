"""Bind the tracked OOM trigger to an explicit runtime without approving recovery."""
import os

from scripts.aws_demo.operator_tools.common import context, runtime_dir
from scripts.demo_console import trigger_oom


def main():
    work = runtime_dir()
    os.environ.setdefault('DEMO_CONSOLE_OOM_CONFIG', str(work / 'oom-console-config.json'))
    os.environ.setdefault('DEMO_CONSOLE_KUBECONFIG', str(work / 'kubeconfig'))
    os.environ.setdefault('DEMO_CONSOLE_KUBE_CONTEXT', context())
    os.environ.setdefault('DEMO_CONSOLE_OOM_CLOCK_SOURCE', 'amazon-time-sync')
    # The tracked trigger owns calibration, --check, identity/CAS and OOM_EXECUTE.
    trigger_oom.main()


if __name__ == '__main__':
    main()
