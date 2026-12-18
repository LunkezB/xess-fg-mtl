# XeSS-FG MTL

[English](README.md) · [Установка](docs/installation.md) · [Совместимость](docs/compatibility.md)

Экспериментальный набор инструментов для Linux и Intel Meteor Lake Xe-LPG (8086:7d55) без блоков XMX. Нужны DirectX 12, совместимый vkd3d-proton и встроенная в игру поддержка XeSS-FG. Проект не добавляет генерацию кадров в другие игры.

Основа — [HHHHanasak1/xess-xmx-linux](https://github.com/HHHHanasak1/xess-xmx-linux). Изменения сохраняют параметры IGC, обеспечивают сборку через MinGW, добавляют игровые профили, временную установку DLL с проверкой хешей, диагностику кадров и анализ замеров.

Цель первого релиза — `v0.1.0-alpha`. Предыдущие запуски Death Stranding 2 через Epic и UMU-Proton относятся к лабораторной версии. Новые адаптеры требуют проверки на оборудовании. Прирост FPS не подтверждён. Не запускайте игры с античитом. Сохраните резервную копию сохранений и используйте отдельный префикс.

## Начало работы

Нужны Linux, Python 3.11+, Git, GCC/G++, MinGW-w64, CMake, Ninja и patch. Из каталога проекта выполните

```bash
python3 xess-mtl doctor
python3 xess-mtl list-profiles
python3 xess-mtl build
python3 xess-mtl run --platform umu --prefix /path/to/prefix --dry-run -- /path/to/game.exe
```

Для игры соберите частный ANV и загрузите IGC командой `python3 xess-mtl build --full`. Для Epic добавьте `--platform epic` и заполните [локальную конфигурацию](docs/installation.md). В Steam укажите в параметрах запуска `python3 /path/to/xess-mtl/xess-mtl run --platform steam -- %command%`. Сначала добавьте `--dry-run` перед разделителем. Для существующей DLL требуется проверенная SHA-256 исходного файла в `--previous`.

После игры закройте также лаунчер. При аварийном завершении закройте все процессы префикса, проверьте `python3 xess-mtl recover --dry-run` и выполните `python3 xess-mtl recover`. До восстановления не удаляйте резервную копию и журнал. Для удаления уберите обёртку и созданные каталоги проекта по [инструкции](docs/installation.md). Системная Mesa не меняется.

[Архитектура](docs/architecture.md) · [Эксперименты и замеры](docs/benchmarks.md) · [Диагностика](docs/troubleshooting.md) · [Добавление профиля](CONTRIBUTING.md) · [Лицензии](THIRD_PARTY.md)
