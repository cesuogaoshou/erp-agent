import argparse
import json, sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from time import perf_counter
from threading import local
from unittest.mock import patch

sys.path.insert(0, str(Path.cwd()))
from backend import prefill
from backend.benchmark_prefill import FIXTURE, LINES
from backend.evaluation import FIELDS

ctx = local()
original = prefill.call_model
def capture(lines, messages):
    ctx.raw = original(lines, messages)
    return ctx.raw

cases = json.loads(FIXTURE.read_text(encoding='utf8'))
for case, group in zip(cases, ('normal','append','edge','edge'), strict=True):
    case['group'] = group
cases.extend(json.loads(FIXTURE.with_name('quote_extraction_extended.json').read_text(encoding='utf8')))

def run(job):
    method, round_no, case = job
    start = perf_counter()
    ctx.raw = {}
    result = {'method': method, 'round': round_no, 'group': case['group'], 'case': case['id']}
    try:
        messages = [{'id': n, 'text': text} for n, text in enumerate(case['messages'], 1)]
        data = prefill.suggest(LINES, messages, method)['suggestion']
    except prefill.ModelUnavailable:
        return {**result, 'failed': True, 'seconds': round(perf_counter()-start, 3)}
    actual = {'freight': data['freight']}
    expected = {'freight': case['expected']['freight']}
    for line in LINES:
        key = line['id']
        for field, value in zip(FIELDS, case['expected'][key], strict=True):
            actual[f'{key}.{field}'] = data['lines'][key][field]
            expected[f'{key}.{field}'] = value
    counts = dict.fromkeys(('correct','missing','wrong'), 0)
    errors = {}
    for field, target in expected.items():
        value = actual[field]
        same = value == target
        if field.endswith('.arrival_at') and value is not None and target is not None:
            same = datetime.fromisoformat(value) == datetime.fromisoformat(target)
        outcome = 'correct' if same else 'missing' if value is None else 'wrong'
        counts[outcome] += 1
        if not same:
            raw = ctx.raw
            if '.' in field:
                line, key = field.split('.')
                raw_lines = raw.get('lines')
                raw_line = raw_lines.get(line) if isinstance(raw_lines, dict) else None
                cell = raw_line.get(key) if isinstance(raw_line, dict) else None
            else:
                cell = raw.get(field)
            errors[field] = {'kind':outcome,'raw_value_present':isinstance(cell,dict) and cell.get('value') is not None}
    return {**result, **counts, 'errors': errors, 'seconds':round(perf_counter()-start,3)}

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--suite', choices=('regression', 'holdout'), default='regression')
    parser.add_argument('--method', choices=('rule', 'model', 'both'), default='both')
    options = parser.parse_args()
    if options.suite == 'holdout':
        cases = json.loads(FIXTURE.with_name('quote_extraction_holdout.json').read_text(encoding='utf8'))
    methods = ('rule', 'model') if options.method == 'both' else (options.method,)
    with patch.object(prefill, 'call_model', capture), ThreadPoolExecutor(max_workers=2) as pool:
        for method in methods:
            for round_no in (1, 2):
                jobs = [(method, round_no, case) for case in cases]
                for row in pool.map(run, jobs):
                    print(json.dumps(row), flush=True)
