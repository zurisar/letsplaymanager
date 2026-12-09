@echo off
chcp 65001 >nul
echo Начинаем компиляцию LetsPlayManager...

:: 1. Удаляем старые сборки, чтобы не было конфликтов
rmdir /s /q "build"
rmdir /s /q "dist"

:: 2. Считаем хеши плагинов
python -c "import hashlib, pathlib; p=pathlib.Path('plugins'); d={f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in sorted(p.glob('*.py'))}; pathlib.Path('core/builtin_hashes.py').write_text(f'BUILTIN_PLUGIN_HASHES = {d!r}\n', encoding='utf-8')"

:: 3. Компилируем чистый код
pyinstaller --noconsole --onedir --name "LetsPlayManager" --icon="assets\icon.ico" main.py

:: 4. Копируем внешние файлы прямо в корень собранной программы
echo Копирование внешних ресурсов...
xcopy /E /I /Y "lang" "dist\LetsPlayManager\lang"
xcopy /E /I /Y "bin" "dist\LetsPlayManager\bin"
xcopy /E /I /Y "assets" "dist\LetsPlayManager\assets"
xcopy /E /I /Y "plugins" "dist\LetsPlayManager\plugins"
xcopy /E /I /Y "extras" "dist\LetsPlayManager\extras"
copy /Y "*.txt" "dist\LetsPlayManager\"

echo.
echo Сборка успешно завершена! Папка dist готова.
pause