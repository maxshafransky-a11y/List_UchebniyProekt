"""Запуск веб-интерфейса и генератора печатных форм на этом компьютере."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--with-model', action='store_true',
                        help='Запустить модель сценария труб из .runtime на 127.0.0.1:18082')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    node = shutil.which('node')
    if not node or not (root / 'print_forms/node_modules/playwright').exists():
        print('Подготовьте Node.js и зависимости print_forms по README.', file=sys.stderr)
        return 1
    env = os.environ.copy()
    if not env.get('SOFFICE') and not shutil.which('soffice') and os.name == 'nt':
        roots = [env.get('ProgramFiles'), 'D:/Program Files']
        for location in filter(None, roots):
            candidate = Path(location) / 'LibreOffice/program/soffice.com'
            if candidate.exists():
                env['SOFFICE'] = str(candidate)
                break
    children = []
    try:
        if args.with_model:
            llama = root / '.runtime/llama/llama-server.exe'
            model = root / '.runtime/models/Qwen3-4B-Instruct-2507-Q4_K_M.gguf'
            if not llama.is_file() or not model.is_file():
                print('Для --with-model нужны llama-server и GGUF по путям из README.', file=sys.stderr)
                return 1
            env.update(INGEST_BASE_URL='http://127.0.0.1:18082/v1', INGEST_MODEL='local-qwen',
                       INGEST_API_KEY='local-only')
            children.append(subprocess.Popen(
                [str(llama), '-m', str(model), '--host', '127.0.0.1', '--port', '18082', '--alias', 'local-qwen',
                 '--ctx-size', '4096', '--parallel', '1', '--batch-size', '256', '--ubatch-size', '128',
                 '--n-gpu-layers', '99', '--no-webui'], cwd=llama.parent, env=env))
        children.append(subprocess.Popen([node, 'server.cjs'], cwd=root / 'print_forms', env=env))
        children.append(subprocess.Popen([sys.executable, '-m', 'uvicorn', 'ingest_api:app', '--host', '127.0.0.1',
                                          '--port', '8000'], cwd=root, env=env))
        print('Веб-интерфейс: http://127.0.0.1:8000/   Печатные формы: http://127.0.0.1:3001/health',
              flush=True)
        while all(child.poll() is None for child in children):
            time.sleep(0.4)
        print('Один из локальных сервисов завершился. Проверьте сообщения запуска и занятость портов.',
              file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == '__main__':
    raise SystemExit(main())
