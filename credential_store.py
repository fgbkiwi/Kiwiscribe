"""Armazenamento seguro de credenciais (keyring do SO) e configurações de automação."""
from __future__ import annotations

import base64
import copy
import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, Tuple
from urllib.parse import parse_qs, urlparse

try:
    import keyring
    from keyring.errors import KeyringError, PasswordDeleteError
except ImportError:  # pragma: no cover - tratado dinamicamente em runtime
    keyring = None  # type: ignore[assignment]
    KeyringError = Exception  # type: ignore[assignment,misc]
    PasswordDeleteError = Exception  # type: ignore[assignment,misc]

try:
    import pyotp
except ImportError:  # pragma: no cover - tratado dinamicamente em runtime
    pyotp = None  # type: ignore[assignment]


APP_NAME = "Kiwiscribe"
KEYRING_SERVICE_NAME = "Kiwiscribe"

SECRET_KEYS = ("zoom_password", "pje_password", "pje_totp_secret")

DEFAULT_AUTOMATION_CONFIG: Dict[str, Any] = {
    "zoom_email": "",
    "zoom_recordings_url": "https://zoom.us/recording/",
    "pje_cpf": "",
    "pje_url": "https://pje.trt10.jus.br/primeirograu/",
    "pje_vara_name": "9ª Vara do Trabalho de Brasília - DF",
    "pje_judge_initials": "JFGB",
    "browser_executable": "",
    "headless": False,
    "confirm_recordings_before_run": True,
    "create_date_subfolder": True,
    "download_base_dir": "",
}


class CredentialStorageError(RuntimeError):
    """Erro quando o cofre seguro de credenciais do sistema não está disponível."""


@dataclass
class AutomationCredentials:
    """Conjunto completo de configurações e credenciais carregadas para automação."""

    zoom_email: str = ""
    zoom_password: str = ""
    zoom_recordings_url: str = "https://zoom.us/recording/"
    pje_cpf: str = ""
    pje_password: str = ""
    pje_totp_secret: str = ""
    pje_url: str = "https://pje.trt10.jus.br/primeirograu/"
    pje_vara_name: str = "9ª Vara do Trabalho de Brasília - DF"
    pje_judge_initials: str = "JFGB"
    browser_executable: str = ""
    headless: bool = False
    confirm_recordings_before_run: bool = True
    create_date_subfolder: bool = True
    download_base_dir: str = ""


def get_app_data_dir() -> str:
    """Retorna o diretório de dados locais do Kiwiscribe (Windows e Linux)."""
    base = (
        os.environ.get("LOCALAPPDATA")
        or os.environ.get("XDG_DATA_HOME")
        or os.path.join(os.path.expanduser("~"), ".local", "share")
    )
    return os.path.join(base, APP_NAME)


def get_automation_config_path() -> str:
    """Caminho do JSON com preferências não sensíveis da automação."""
    return os.path.join(get_app_data_dir(), "automation_config.json")


def get_keyring_status() -> Tuple[bool, str]:
    """Verifica se há um backend de cofre seguro ativo no sistema operacional."""
    if keyring is None:
        return False, "keyring não instalado"
    try:
        backend = keyring.get_keyring()
    except Exception as exc:
        return False, f"erro ao consultar keyring: {exc}"

    backend_mod = getattr(type(backend), "__module__", "") or ""
    backend_cls = getattr(type(backend), "__qualname__", "") or type(backend).__name__
    backend_name = f"{backend_mod}.{backend_cls}" if backend_mod else backend_cls
    lowered = backend_name.lower()

    if ".backends.fail." in lowered or ".backends.null." in lowered or lowered.startswith(("fail.", "null.")):
        return False, backend_name
    return True, backend_name


def _require_keyring() -> str:
    """Garante que o cofre seguro do sistema está disponível, senão lança CredentialStorageError."""
    available, backend_name = get_keyring_status()
    if not available:
        raise CredentialStorageError(
            "O cofre seguro de credenciais do sistema operacional não está disponível "
            f"(backend: {backend_name}). Senhas e segredos não são gravados em texto plano."
        )
    return backend_name


def load_automation_config() -> Dict[str, Any]:
    """Carrega configurações não sensíveis de automação, aplicando defaults."""
    cfg = copy.deepcopy(DEFAULT_AUTOMATION_CONFIG)
    path = get_automation_config_path()
    if not os.path.exists(path):
        return cfg

    try:
        with open(path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            for key, default_val in DEFAULT_AUTOMATION_CONFIG.items():
                if key in loaded:
                    if isinstance(default_val, bool):
                        cfg[key] = bool(loaded[key])
                    elif isinstance(default_val, str):
                        cfg[key] = str(loaded[key] or "")
                    else:
                        cfg[key] = loaded[key]
    except (OSError, json.JSONDecodeError):
        pass
    return cfg


def save_automation_config(cfg: Dict[str, Any]) -> str:
    """Salva configurações não sensíveis em JSON, garantindo exclusão de segredos."""
    sanitized: Dict[str, Any] = {}
    for key, default_val in DEFAULT_AUTOMATION_CONFIG.items():
        if key in SECRET_KEYS:
            continue
        val = cfg.get(key, default_val)
        if isinstance(default_val, bool):
            sanitized[key] = bool(val)
        elif isinstance(default_val, str):
            sanitized[key] = str(val or "").strip() if key != "browser_executable" else str(val or "").strip()
        else:
            sanitized[key] = val

    path = get_automation_config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sanitized, f, indent=4, ensure_ascii=False)
    return path


def get_secret(key: str, *, raise_on_unavailable: bool = True) -> str:
    """Obtém um segredo do cofre seguro do sistema operacional."""
    if key not in SECRET_KEYS:
        raise ValueError(f"Chave de segredo desconhecida: {key}")

    available, _ = get_keyring_status()
    if not available:
        if raise_on_unavailable:
            _require_keyring()
        return ""

    try:
        value = keyring.get_password(KEYRING_SERVICE_NAME, key)
        return value or ""
    except KeyringError as exc:
        if raise_on_unavailable:
            raise CredentialStorageError(f"Erro ao ler segredo '{key}' do cofre: {exc}") from exc
        return ""


def set_secret(key: str, value: str) -> None:
    """Grava ou remove um segredo no cofre seguro do sistema operacional."""
    if key not in SECRET_KEYS:
        raise ValueError(f"Chave de segredo desconhecida: {key}")
    _require_keyring()

    if not value:
        delete_secret(key)
        return

    try:
        keyring.set_password(KEYRING_SERVICE_NAME, key, value)
    except KeyringError as exc:
        raise CredentialStorageError(f"Erro ao salvar segredo '{key}' no cofre: {exc}") from exc


def delete_secret(key: str) -> None:
    """Remove um segredo do cofre seguro do sistema operacional."""
    if key not in SECRET_KEYS:
        raise ValueError(f"Chave de segredo desconhecida: {key}")
    _require_keyring()

    try:
        keyring.delete_password(KEYRING_SERVICE_NAME, key)
    except PasswordDeleteError:
        pass
    except KeyringError as exc:
        raise CredentialStorageError(f"Erro ao remover segredo '{key}' do cofre: {exc}") from exc


def load_credentials(*, strict: bool = True) -> AutomationCredentials:
    """Carrega configurações JSON + segredos do keyring em AutomationCredentials."""
    cfg = load_automation_config()
    return AutomationCredentials(
        zoom_email=cfg["zoom_email"],
        zoom_password=get_secret("zoom_password", raise_on_unavailable=strict),
        zoom_recordings_url=cfg["zoom_recordings_url"] or DEFAULT_AUTOMATION_CONFIG["zoom_recordings_url"],
        pje_cpf=cfg["pje_cpf"],
        pje_password=get_secret("pje_password", raise_on_unavailable=strict),
        pje_totp_secret=get_secret("pje_totp_secret", raise_on_unavailable=strict),
        pje_url=cfg["pje_url"] or DEFAULT_AUTOMATION_CONFIG["pje_url"],
        pje_vara_name=cfg["pje_vara_name"] or DEFAULT_AUTOMATION_CONFIG["pje_vara_name"],
        pje_judge_initials=cfg["pje_judge_initials"],
        browser_executable=cfg["browser_executable"],
        headless=bool(cfg["headless"]),
        confirm_recordings_before_run=bool(cfg["confirm_recordings_before_run"]),
        create_date_subfolder=bool(cfg["create_date_subfolder"]),
        download_base_dir=cfg["download_base_dir"],
    )


def get_credentials_summary() -> Dict[str, Any]:
    """Retorna apenas indicadores booleanos/não-sensíveis para exibição na interface."""
    keyring_ok, keyring_backend = get_keyring_status()
    cfg = load_automation_config()

    has_zoom_pwd = False
    has_pje_pwd = False
    has_totp = False
    if keyring_ok:
        has_zoom_pwd = bool(get_secret("zoom_password", raise_on_unavailable=False))
        has_pje_pwd = bool(get_secret("pje_password", raise_on_unavailable=False))
        has_totp = bool(get_secret("pje_totp_secret", raise_on_unavailable=False))

    zoom_ready = bool(cfg.get("zoom_email", "").strip()) and has_zoom_pwd
    pje_ready = bool(clean_cpf(cfg.get("pje_cpf", ""))) and has_pje_pwd

    return {
        "zoom_ready": zoom_ready,
        "pje_ready": pje_ready,
        "totp_configured": has_totp,
        "keyring_ok": keyring_ok,
        "keyring_backend": keyring_backend,
    }


def clean_cpf(cpf: str) -> str:
    """Remove pontos, traços e espaços de um CPF."""
    return re.sub(r"\D", "", cpf or "")


def normalize_totp_secret(raw: str) -> str:
    """Normaliza um segredo Base32 ou URI otpauth://totp/... e valida decodificação."""
    text = (raw or "").strip()
    if not text:
        raise ValueError("Segredo TOTP vazio.")

    if text.lower().startswith("otpauth://"):
        parsed = urlparse(text)
        params = parse_qs(parsed.query)
        secrets = params.get("secret")
        if not secrets or not secrets[0].strip():
            raise ValueError("A URI otpauth:// informada não contém o parâmetro 'secret'.")
        text = secrets[0]

    cleaned = re.sub(r"[\s-]+", "", text).upper()
    if not cleaned:
        raise ValueError("Segredo TOTP vazio após limpeza.")

    if not re.fullmatch(r"[A-Z2-7]+=*", cleaned):
        raise ValueError("Segredo TOTP inválido: deve estar em formato Base32 (A-Z, 2-7).")

    unpadded = cleaned.rstrip("=")
    if not unpadded:
        raise ValueError("Segredo TOTP inválido.")

    padded = unpadded + "=" * ((8 - len(unpadded) % 8) % 8)
    try:
        decoded = base64.b32decode(padded, casefold=False)
    except Exception as exc:
        raise ValueError(f"Falha ao decodificar segredo TOTP Base32: {exc}") from exc

    if not decoded:
        raise ValueError("Segredo TOTP decodificou para vazio.")
    if len(decoded) * 8 < 80:
        raise ValueError("Segredo TOTP muito curto (mínimo de 16 caracteres Base32 / 80 bits).")

    return unpadded


def generate_totp_code(secret: str, min_remaining_seconds: int = 4) -> Tuple[str, int]:
    """Gera código TOTP de 6 dígitos aguardando virada se faltar pouco tempo."""
    if pyotp is None:
        raise RuntimeError("Biblioteca 'pyotp' não está instalada.")

    class _CompatTOTP(pyotp.TOTP):
        min_secret_length_bits = 80

    normalized = normalize_totp_secret(secret)
    totp = _CompatTOTP(normalized)

    now = time.time()
    remaining = 30 - (int(now) % 30)
    if remaining < min_remaining_seconds:
        time.sleep(remaining + 0.5)
        now = time.time()
        remaining = 30 - (int(now) % 30)

    code = totp.at(now)
    return code, remaining
