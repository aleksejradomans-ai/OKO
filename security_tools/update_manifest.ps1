# security_tools\update_manifest.ps1
#
# ОБНОВЛЕНО (см. историю решений — аудит блоков №3-4): добавлены файлы,
# затронутые правками этой сессии: static_analyzer.py уже был в блоке №1
# (изменён повторно — SYS_PATH_ALLOWED_FILES), новые записи —
# knowledge_indexer.py (threading.Lock), process_watchdog.py (resilient
# main loop), oko_rag/indexer.py (SHA256).
#
# B36 fix2: манифест сверяет src/integrity_manifest.py — PatchApplier.apply вызывает её перед каждым
# применением (несовпадение / нет файла / битая строка -> отказ) и не патчит файлы этого списка и сам
# манифест. Пути — относительно КОРНЯ репозитория (сверка идёт от корня, не от project_root PatchApplier).
# Под охраной и сам механизм: src\integrity_manifest.py и этот скрипт (B36 fix3, IM-SELF).
# Пересчитывать после каждой согласованной правки файлов списка; строки: <SHA256> <путь через \>.
$files = @(
    "src\patch_applier.py",
    "src\static_analyzer.py",
    "src\sandbox_environment.py",
    "src\path_guard.py",
    "src\snapshot_manager.py",
    "src\test_patch_applier.py",
    "src\test_static_analyzer.py",
    "src\test_sandbox_environment.py",
    "src\test_path_guard.py",
    "src\test_snapshot_manager.py",
    "src\knowledge_indexer.py",
    "src\process_watchdog.py",
    "oko_rag\indexer.py",
    "src\integrity_manifest.py",
    "security_tools\update_manifest.ps1"
)
$manifestPath = "security_tools\manifest.sha256"

$hashList = @()
foreach ($file in $files) {
    if (Test-Path $file) {
        $hash = (Get-FileHash -Path $file -Algorithm SHA256).Hash
        $hashList += "$hash $file"
    } else {
        Write-Error "Файл $file не найден!"
        exit 1
    }
}

$hashList | Out-File -FilePath $manifestPath -Encoding utf8
Write-Host "Манифест обновлен: $manifestPath ($($files.Count) файлов)"
