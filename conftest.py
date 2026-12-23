import sys
import os

# --- Защита боевых данных ---
# B45 ISO-1 / ISO-2 (Operator Q3=[1] 21.12): the same whitelist of the environment as src/conftest.py, applied here
# first (the root conftest loads before src/conftest.py); see src/env_isolation.py.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "src"))
import env_isolation as _env_isolation  # noqa: E402
_env_isolation.apply()


# Принудительно добавляем текущую директорию (корень репозитория) в список мест, 
# где Python ищет модули. Теперь import src.xxx будет работать всегда.
sys.path.insert(0, os.path.abspath(os.getcwd()))