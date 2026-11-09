#!/usr/bin/env python3
"""Pure host classifier for a future owned keyboard control. Does not launch it.
The native owner must supply bounded logs and authoritative controller metadata,
with audit captured from the actual child's kernel trailer, never self-report.
No current artifact is a native GO or a passing native result.
"""
import argparse
import json
from pathlib import Path

def classify(rows, control):
    assert control['controller_source_pins_matched'] is True
    assert control['candidate_source_pins_matched'] is True
    assert control['fresh_prefix'] is True and control['app_launched'] is False
    assert control['group_hardstop_seconds'] <= 25 and control['operation_limit_seconds'] <= 20
    assert control['whole_group_reaped'] is True and control['timed_out'] is False
    assert control['client_exit_status'] == 0 and control['provider_exited_cleanly'] is True
    audit = control['kernel_child_audit_words']
    generation = control['actual_provider_generation']
    assert len(audit) == 8 and all(type(w) is int and 0 <= w < 2**32 for w in audit)
    assert audit[5] == control['actual_owned_child_pid'] and audit[7] and generation > 0
    for row in rows:
        text = str(row.get('event', '')) + str(row.get('stage', ''))
        assert 'refused' not in text and 'exception' not in text and 'timeout' not in text
    ready = [r for r in rows if r.get('event') == 'hid-anonymous-bs-listener-ready']
    assert len(ready) == 1
    ready = ready[0]
    assert ready['keyboard_endpoint_service'] == 'BKKeyboardService'
    assert ready['keyboard_port'] == ready['port'] and ready['keyboard_port'] > 0
    assert ready['keyboard_root_port_same_task_name'] is True
    commits = [r for r in rows if r.get('event') == 'keyboard-subscription-committed']
    assert commits and any(r['enabled'] is True for r in commits)
    assert any(r['enabled'] is False for r in commits) and commits[-1]['enabled'] is False
    for row in commits:
        assert row['audit_words'] == audit and row['generation'] == generation
        assert row['registration_enabled'] is False and row['registered_sources'] == 0
        assert row['snapshot_count'] == 0 and row['snapshot_immutable'] is True
        assert row['snapshot_source'] == 'actual-owned-registry'
        assert row['full_audit_current_context_live_lease_before_after'] is True
        assert row['callbacks_sent'] == 0
    finals = [r for r in rows if r.get('role') == 'keyboard-client'
              and r.get('stage') == 'genuine-empty-array-returned-parent-validation-required']
    assert len(finals) == 1 and finals[0]['result'] == 0
    assert finals[0]['audit_words'] == audit and finals[0]['generation'] == generation
    return {'control': 'genuine-keyboard-client-empty-owned-registry', 'passed': True,
            'registered_keyboards': 0, 'actual_input': False, 'ui_passed': False}

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--rows', type=Path, required=True)
    ap.add_argument('--controller', type=Path, required=True)
    args = ap.parse_args()
    try:
        # Owner extracts bounded JSON rows from the existing stdout/UIS streams.
        rows = [json.loads(line) for line in args.rows.read_text().splitlines() if line.strip()]
        result = classify(rows, json.loads(args.controller.read_text()))
    except (AssertionError, KeyError, ValueError, OSError, TypeError):
        result = {'passed': False, 'reason': 'missing-or-refused-owned-control-evidence'}
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result['passed'] else 1)

if __name__ == '__main__':
    main()
