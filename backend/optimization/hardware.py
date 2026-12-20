import importlib
import os
import platform
import resource
import subprocess
from typing import Any, Dict, List

import httpx
from pydantic import BaseModel, Field


class HardwareProfile(BaseModel):
    machine: str
    cpu_brand: str
    cpu_count: int
    total_ram_gb: float
    process_rss_mb: float
    installed_ml_packages: Dict[str, str] = Field(default_factory=dict)
    ollama_reachable: bool = False
    ollama_models: List[Dict[str, Any]] = Field(default_factory=list)
    local_finetuning_feasible: bool = False
    feasibility_reason: str = ""


class HardwareProfiler:
    """Measures host RAM, CPU, installed ML stack, and local Ollama runtime availability."""

    @staticmethod
    def _read_sysctl(key: str, default: str = "") -> str:
        try:
            out = subprocess.check_output(["sysctl", "-n", key], stderr=subprocess.DEVNULL, text=True)
            return out.strip()
        except Exception:
            return default

    @staticmethod
    def _installed_packages() -> Dict[str, str]:
        pkgs: Dict[str, str] = {}
        for name in ("torch", "transformers", "peft", "trl", "mlx", "mlx_lm", "bitsandbytes"):
            try:
                mod = importlib.import_module(name)
                pkgs[name] = str(getattr(mod, "__version__", "installed"))
            except Exception:
                continue
        return pkgs

    @staticmethod
    def _process_rss_mb() -> float:
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # macOS reports ru_maxrss in bytes; Linux reports KiB
        if platform.system().lower() == "darwin":
            return round(rss / (1024.0 * 1024.0), 2)
        return round(rss / 1024.0, 2)

    @classmethod
    async def profile(cls, ollama_base: str = "http://127.0.0.1:11434") -> HardwareProfile:
        machine = platform.machine()
        cpu_brand = cls._read_sysctl("machdep.cpu.brand_string") or platform.processor() or machine
        cpu_count = os.cpu_count() or 1
        raw_mem = cls._read_sysctl("hw.memsize")
        total_ram_gb = round(int(raw_mem) / (1024.0 ** 3), 2) if raw_mem.isdigit() else 0.0
        pkgs = cls._installed_packages()
        rss_mb = cls._process_rss_mb()

        ollama_reachable = False
        ollama_models: List[Dict[str, Any]] = []
        try:
            async with httpx.AsyncClient(timeout=2.5) as client:
                resp = await client.get(f"{ollama_base.rstrip('/')}/api/tags")
                if resp.status_code == 200:
                    ollama_reachable = True
                    for m in resp.json().get("models", []):
                        ollama_models.append({
                            "name": m.get("name"),
                            "size_gb": round((m.get("size") or 0) / (1024.0 ** 3), 2),
                            "parameter_size": (m.get("details") or {}).get("parameter_size"),
                            "quantization": (m.get("details") or {}).get("quantization_level"),
                        })
        except Exception:
            pass

        has_training_stack = any(k in pkgs for k in ("torch", "peft", "mlx_lm"))
        enough_ram = total_ram_gb >= 16.0
        feasible = has_training_stack and enough_ram
        if not enough_ram:
            reason = (
                f"Local LoRA fine-tuning disabled on {cpu_brand} ({total_ram_gb} GB unified RAM < 16 GB minimum; "
                "3B adapter training risks severe swap/OOM and requires external GPU compute)."
            )
        elif not has_training_stack:
            reason = (
                "Local LoRA training libraries (torch/peft or mlx_lm) are not installed; "
                "keeping prompt/dispatch optimization and baseline evaluation active."
            )
        else:
            reason = "Hardware and training packages meet minimum local adapter requirements."

        return HardwareProfile(
            machine=machine,
            cpu_brand=cpu_brand,
            cpu_count=cpu_count,
            total_ram_gb=total_ram_gb,
            process_rss_mb=rss_mb,
            installed_ml_packages=pkgs,
            ollama_reachable=ollama_reachable,
            ollama_models=ollama_models,
            local_finetuning_feasible=feasible,
            feasibility_reason=reason,
        )

