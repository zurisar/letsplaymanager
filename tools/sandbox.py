import argparse
import os
import shutil
import subprocess
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SANDBOX_DIR = os.path.join(BASE_DIR, "sandbox_data")
PROD_DATA_DIR = os.path.join(os.path.expanduser("~"), "Documents", "LetsPlayManager")

# На случай, если в боевой папке данных случайно лежат тяжёлые медиафайлы
IGNORED_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".wav", ".flac"}


def _is_safe_target(target_dir: str) -> bool:
    norm_target = os.path.normcase(os.path.abspath(target_dir))
    norm_prod = os.path.normcase(os.path.abspath(PROD_DATA_DIR))
    norm_home = os.path.normcase(os.path.abspath(os.path.expanduser("~")))
    norm_root = os.path.normcase(os.path.abspath(os.sep))
    return norm_target not in {norm_prod, norm_home, norm_root}


def _wipe_dir(target_dir: str) -> None:
    if not _is_safe_target(target_dir):
        raise RuntimeError(f"Отказ в очистке защищённой директории: {target_dir}")
    if os.path.exists(target_dir):
        shutil.rmtree(target_dir)


def _ignore_heavy_files(_dir: str, entries: list[str]) -> list[str]:
    ignored = []
    for name in entries:
        if name == "run.log":
            ignored.append(name)
            continue
        _, ext = os.path.splitext(name)
        if ext.lower() in IGNORED_EXTENSIONS:
            ignored.append(name)
    return ignored


def main() -> None:
    parser = argparse.ArgumentParser(description="Запуск LetsPlayManager в изолированной песочнице.")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--reuse",
        action="store_true",
        help="Запустить в существующей песочнице без очистки данных (проверка перезапуска).",
    )
    mode_group.add_argument(
        "--clone-prod",
        action="store_true",
        help="Скопировать БД, конфиги и шаблоны из боевого профиля в песочницу и запустить.",
    )
    mode_group.add_argument(
        "--clean",
        action="store_true",
        help="Только удалить папку песочницы без запуска программы.",
    )
    parser.add_argument(
        "--dir",
        default=DEFAULT_SANDBOX_DIR,
        help=f"Путь к папке песочницы (по умолчанию: {DEFAULT_SANDBOX_DIR})",
    )
    args = parser.parse_args()
    sandbox_dir = os.path.abspath(args.dir)

    if args.clean:
        _wipe_dir(sandbox_dir)
        print(f"[SANDBOX] Папка очищена: {sandbox_dir}")
        return

    if args.clone_prod:
        if not os.path.exists(PROD_DATA_DIR):
            print(f"[SANDBOX] Боевая папка не найдена: {PROD_DATA_DIR}")
            sys.exit(1)
        _wipe_dir(sandbox_dir)
        shutil.copytree(PROD_DATA_DIR, sandbox_dir, ignore=_ignore_heavy_files)
        print(f"[SANDBOX] Склонированы данные из {PROD_DATA_DIR} -> {sandbox_dir}")
    elif args.reuse:
        os.makedirs(sandbox_dir, exist_ok=True)
        print(f"[SANDBOX] Повторный запуск в существующей среде: {sandbox_dir}")
    else:
        _wipe_dir(sandbox_dir)
        os.makedirs(sandbox_dir, exist_ok=True)
        print(f"[SANDBOX] Чистый first_run: {sandbox_dir}")

    env = os.environ.copy()
    env["LPM_DATA_DIR"] = sandbox_dir

    main_script = os.path.join(BASE_DIR, "main.py")
    subprocess.run([sys.executable, main_script], cwd=BASE_DIR, env=env)


if __name__ == "__main__":
    main()