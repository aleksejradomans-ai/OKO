"""secret_names.py -- B46 (B45c-6, B45d-3): ONE list of the words that make an environment variable a secret.

Three places filter an environment by name: the test process (env_isolation.allowed), the patch sandbox
(sandbox_environment.safe_subprocess_env) and a step launched by the KPP (kpp.launch_env). Before B46 each had its own
list and each missed something the others knew. The list is the union; a name is judged, a value is never read.
Limit: a secret under a neutral name (DB_LOGIN=...) is not recognised by any list of words."""
import re

WORDS = ("TOKEN", "SECRET", "PASS", "KEY", "CREDENTIAL", "AUTH", "COOKIE")
SECRET_NAME_RE = re.compile("|".join(WORDS) + r"|_PAT$", re.IGNORECASE)
