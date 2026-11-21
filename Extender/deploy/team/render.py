#!/usr/bin/env python3
"""인프라가 PV와 RBAC을 준비한 팀 클러스터용 YAML을 생성한다."""

import argparse
from pathlib import Path
import re


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, help='GHCR 이미지의 전체 @sha256 주소')
    parser.add_argument('--output', required=True, type=Path, help='생성한 YAML을 저장할 디렉터리')
    parser.add_argument('--storage-node', default='gpu-3070')
    parser.add_argument('--pull-secret', default='gpu-extender-ghcr')
    args = parser.parse_args()
    if not re.fullmatch(r'ghcr\.io/[a-z0-9._/-]+@sha256:[a-f0-9]{64}', args.image):
        parser.error('--image에는 태그 대신 GHCR 다이제스트 주소를 지정한다.')
    for label, value in [('storage-node', args.storage_node), ('pull-secret', args.pull_secret)]:
        if len(value) > 253 or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', value):
            parser.error(f'--{label} 값이 올바른 Kubernetes 이름이 아니다.')

    templates = Path(__file__).resolve().parent.parent
    keep = {'extender.yaml': {'Service', 'Deployment'},
            'ledger-storage.yaml': {'PersistentVolumeClaim'}}
    filenames = ['extender.yaml', 'ledger-init.yaml', 'ledger-storage.yaml',
                 'scheduler-baselines.yaml', 'scheduler-p1.yaml', 'scheduler-p2.yaml']
    args.output.mkdir(parents=True, exist_ok=True)
    for filename in filenames:
        text = (templates / filename).read_text(encoding='utf-8')
        documents = re.split(r'(?m)^---\s*$', text)
        if filename in keep:
            documents = [document for document in documents
                         if re.search(r'(?m)^kind: (\S+)', document).group(1) in keep[filename]]
        text = '\n---\n'.join(document.strip() for document in documents)
        text = text.replace('REPLACE_STORAGE_NODE', args.storage_node)
        text = text.replace('gpu-extender:review', args.image)
        if filename in {'extender.yaml', 'ledger-init.yaml'}:
            text = text.replace('      nodeSelector:',
                                f'      imagePullSecrets:\n        - name: {args.pull_secret}\n      nodeSelector:')
        (args.output / filename).write_text(text + '\n', encoding='utf-8')
    print(f'생성 완료: {args.output.resolve()}')


if __name__ == '__main__':
    main()
