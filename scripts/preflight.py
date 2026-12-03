"""Check local startup prerequisites without importing the app or calling APIs."""
import argparse
from importlib.metadata import PackageNotFoundError, version
import os
from pathlib import Path
import sys

from packaging.requirements import Requirement


def pinned_requirements(path, ancestors=()):
    """Read trusted checked-in includes, rejecting cycles and unpinned entries."""
    path = Path(path).resolve()
    if path in ancestors:
        raise ValueError('Cyclic requirements include.')
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('-r '):
            yield from pinned_requirements(path.parent / line[3:].strip(), (*ancestors, path))
            continue
        requirement = Requirement(line)
        if requirement.marker and not requirement.marker.evaluate():
            continue
        pins = list(requirement.specifier)
        if len(pins) != 1 or pins[0].operator != '==' or '*' in pins[0].version:
            raise ValueError('Startup checks require exact dependency pins.')
        yield requirement.name, pins[0].version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--require-api-key', action='store_true',
                        help='Fail if server environment has no API key.')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    problems = []
    print('Local prerequisite check — no network requests or API charges.')
    print(f'Python: {sys.version.split()[0]}')
    for name, expected in pinned_requirements(root / 'requirements.txt'):
        try:
            installed = version(name)
        except PackageNotFoundError:
            problems.append(f'{name}: missing')
            continue
        if installed != expected:
            problems.append(f'{name}: installed {installed}; pinned {expected}')
        else:
            print(f'OK: {name} {installed}')
    provider = (os.environ.get('AI_PROVIDER') or 'openai').strip().lower()
    key_var = f'{provider.upper()}_API_KEY' if provider in ('openai', 'gemini') else 'OPENAI_API_KEY'
    has_key = bool(os.environ.get(key_var, '').strip())
    print('API key: ' + ('configured (value hidden)' if has_key else 'not configured'))
    if args.require_api_key and not has_key:
        problems.append(f'Set {key_var} in the server environment for AI mode.')
    if not has_key:
        print('Local PDF preview does not need an API key.')
    print('This does not verify credits, model access, AI quality or deployment readiness.')
    if problems:
        for problem in problems:
            print(f'ACTION: {problem}')
        print('Install project dependencies using: python -m pip install -r requirements.txt')
        return 1
    print('Prerequisites present. Start API from root: python -m uvicorn api.main:app --host 127.0.0.1 --port 8000')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
