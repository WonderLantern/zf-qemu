#!/usr/bin/env python3
"""Generate a per-file provenance map for the maintained qemu/ overlay.

Facts only:
- compares every file in qemu/source-manifest.json with local qemu/<path>;
- verifies upstream QEMU base blobs with git show <revision>:<path> when
  --upstream-git is supplied (manifest upstream_sha256 must match the blob);
- compares against each --donor NAME=PATH git HEAD (or --donor-rev) by the
  same relative path;
- reports each file's origin as "undetermined" unless an explicit documented
  file-level attribution exists; hash relations are not proof of provenance.

The output JSON contains no local absolute paths: only repository identities,
revisions and hashes.
"""
import argparse
import difflib
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git_blob(repo, revision, relative):
    try:
        return subprocess.check_output(
            ['git', '-C', str(repo), 'show', revision + ':' + relative],
            stderr=subprocess.DEVNULL)
    except (subprocess.CalledProcessError, OSError):
        return None


def git_head(repo):
    return subprocess.check_output(['git', '-C', str(repo), 'rev-parse', 'HEAD'],
                                   text=True).strip()


def diff_stats(local, reference):
    local_lines = local.decode('utf-8', 'replace').splitlines()
    ref_lines = reference.decode('utf-8', 'replace').splitlines()
    matcher = difflib.SequenceMatcher(None, ref_lines, local_lines)
    insertions = deletions = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == 'replace':
            deletions += i2 - i1
            insertions += j2 - j1
        elif tag == 'delete':
            deletions += i2 - i1
        elif tag == 'insert':
            insertions += j2 - j1
    return {'reference_lines': len(ref_lines), 'local_lines': len(local_lines),
            'insertions': insertions, 'deletions': deletions}


def spdx_id(data):
    for line in data.decode('utf-8', 'replace').splitlines()[:25]:
        marker = 'SPDX-License-Identifier:'
        if marker in line:
            return line.split(marker, 1)[1].strip()
    return None


def parse_donors(specs, revisions, urls):
    donors = []
    for spec in specs:
        if '=' not in spec:
            raise ValueError('--donor wants NAME=PATH')
        name, path = spec.split('=', 1)
        if not name or name in {d['name'] for d in donors}:
            raise ValueError('donor names must be unique and non-empty: ' + name)
        repo = Path(path).expanduser().resolve()
        revision = revisions.get(name) or git_head(repo)
        donors.append({'name': name, 'path': repo, 'revision': revision,
                       'repo': urls.get(name)})
    return donors


DOCUMENTED_ATTRIBUTIONS = [
    {
        'attribution_kind': 'documented_file_adaptation',
        'file_level_mapping': True,
        'files': ['plugins/zftrace.c'],
        'from': 'WonderLantern/z8-qemu plugins/z8trace.c (plugin adapted for QEMU 10.2.4 API v5; design credits RdWing/z63-qemu observation mechanisms)',
        'license': 'GPL-2.0-or-later',
        'evidence': 'NOTICE.md',
        'commit': 'unknown',
    },
    {
        'attribution_kind': 'documented_file_adaptation',
        'file_level_mapping': True,
        'files': ['zf_qemu/sd_export.py'],
        'from': 'WonderLantern/Z50II-QEMU read-only FAT32/DCIM capture export',
        'license': 'GPL-2.0-or-later',
        'evidence': 'NOTICE.md',
        'commit': 'unknown',
    },
    {
        'attribution_kind': 'documented_file_adaptation',
        'file_level_mapping': True,
        'files': ['tools/verify_ui.py'],
        'from': 'WonderLantern/z7-qemu local WebUI verification pattern',
        'license': 'GPL-2.0-or-later',
        'evidence': 'README.md',
        'commit': 'unknown',
    },
    {
        'attribution_kind': 'design_reference',
        'file_level_mapping': False,
        'files': ['zf_qemu/gui_server.py', 'zf_qemu/gui.html'],
        'from': 'WonderLantern/z8-qemu WebUI request-boundary, session-token and stale-state design (README acknowledgement only; not a file-level adaptation statement)',
        'license': 'unknown',
        'evidence': 'README.md',
        'commit': 'unknown',
    },
]


def build_map(repo, upstream_git=None, donors=()):
    repo = Path(repo).resolve()
    manifest_path = repo / 'qemu' / 'source-manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    revision = manifest['revision']
    summary = {
        'total_files': 0,
        'upstream': {'identical': 0, 'modified': 0, 'new': 0, 'base_blob_verified': 0},
        'origins': {'undetermined': 0},
        'donor_matches': {donor['name']: {'identical': 0, 'modified': 0, 'absent': 0}
                          for donor in donors},
        'with_spdx': 0,
        'without_spdx': 0,
    }
    files = {}
    for relative in sorted(manifest['files']):
        record = manifest['files'][relative]
        path = repo / 'qemu' / relative
        if not path.is_file():
            raise ValueError('missing overlay file: ' + relative)
        local = path.read_bytes()
        local_sha = sha(local)
        upstream_record = {'revision': revision,
                           'upstream_sha256': record.get('upstream_sha256')}
        if record.get('upstream_sha256'):
            up_sha = record['upstream_sha256']
            verified = False
            clean = None
            if upstream_git is not None:
                clean = git_blob(upstream_git, revision, relative)
                verified = clean is not None and sha(clean) == up_sha
            state = 'identical' if local_sha == up_sha else 'modified'
            upstream_record['state'] = state
            upstream_record['base_blob_verified'] = verified
            if verified:
                summary['upstream']['base_blob_verified'] += 1
                if state == 'modified':
                    upstream_record['diff'] = diff_stats(local, clean)
            summary['upstream'][state] += 1
        else:
            upstream_record['state'] = 'new'
            upstream_record['base_blob_verified'] = False
            summary['upstream']['new'] += 1
        donor_records = {}
        identical_donors = []
        for donor in donors:
            blob = git_blob(donor['path'], donor['revision'], relative)
            if blob is None:
                donor_records[donor['name']] = {'match': 'absent'}
                summary['donor_matches'][donor['name']]['absent'] += 1
                continue
            if sha(blob) == local_sha:
                match_state = 'identical'
                identical_donors.append(donor['name'])
            else:
                match_state = 'modified'
            summary['donor_matches'][donor['name']][match_state] += 1
            item = {'match': match_state, 'revision': donor['revision']}
            if match_state == 'modified':
                item['diff'] = diff_stats(local, blob)
            donor_records[donor['name']] = item
        origin = 'undetermined'
        if not record.get('upstream_sha256'):
            if identical_donors:
                note = ('not present in upstream manifest; byte-identical to checked donor commit(s) ' +
                        ','.join(identical_donors) + ' at the same relative path; origin undetermined')
            else:
                present = [name for name, item in donor_records.items()
                           if item['match'] == 'modified']
                if present:
                    note = ('not present in upstream manifest; path present in ' + ','.join(present) +
                            ' but content differs; origin undetermined')
                else:
                    note = 'not present in upstream manifest or checked donor commits; origin undetermined'
        else:
            relation = ('same as upstream manifest hash' if upstream_record['state'] == 'identical'
                        else 'differs from verified upstream base blob' if upstream_record.get('base_blob_verified')
                        else 'differs from manifest upstream hash (base blob not independently verified)')
            note = relation + '; origin undetermined (relation is not proof of authorship/provenance)'
        license_id = spdx_id(local)
        summary['with_spdx' if license_id else 'without_spdx'] += 1
        summary['origins']['undetermined'] += 1
        files[relative] = {
            'overlay_sha256': local_sha,
            'bytes': len(local),
            'spdx': license_id,
            'upstream': upstream_record,
            'donor_matches': donor_records,
            'origin': origin,
            'note': note,
        }
    summary['total_files'] = len(files)
    upstream_git_meta = {
        'repo': manifest.get('upstream'),
        'version': manifest.get('version'),
        'revision': revision,
    }
    donor_meta = [{
        'name': donor['name'],
        'repo': donor['repo'],
        'revision': donor['revision'],
        'method': 'git show <revision>:<same relative path>; sha256 compared with qemu/<path>',
    } for donor in donors]
    return {
        'schema': 1,
        'generator': 'tools/source_map.py',
        'scope': 'qemu/ overlay files listed in qemu/source-manifest.json (working tree snapshot)',
        'origin_policy': 'origin is undetermined unless an explicit documented file-level attribution exists; upstream/donor hash comparisons are relations, not proof of provenance',
        'upstream': upstream_git_meta,
        'donors_checked': donor_meta,
        'summary': summary,
        'documented_attributions': DOCUMENTED_ATTRIBUTIONS,
        'files': files,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path('.'))
    parser.add_argument('--upstream-git', type=Path)
    parser.add_argument('--donor', action='append', default=[], metavar='NAME=PATH')
    parser.add_argument('--donor-rev', action='append', default=[], metavar='NAME=REV')
    parser.add_argument('--donor-url', action='append', default=[], metavar='NAME=URL')
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        revisions = {}
        for item in args.donor_rev:
            if '=' not in item:
                raise ValueError('--donor-rev wants NAME=REV')
            name, value = item.split('=', 1)
            revisions[name] = value
        urls = {}
        for item in args.donor_url:
            if '=' not in item:
                raise ValueError('--donor-url wants NAME=URL')
            name, value = item.split('=', 1)
            urls[name] = value
        donors = parse_donors(args.donor, revisions, urls)
        report = build_map(args.repo, args.upstream_git, donors)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, 'source_map: %s\n' % exc)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n',
                           encoding='utf-8')
    print(json.dumps(report['summary'], ensure_ascii=False))


if __name__ == '__main__':
    main()
