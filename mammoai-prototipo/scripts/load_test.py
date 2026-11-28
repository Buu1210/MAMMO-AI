"""
Prueba de carga para la API REST de MammoAI (solo librería estándar).

Genera N peticiones multipart concurrentes contra ``POST /api/v1/analyze``
y reporta latencia (media, p50, p95, p99, mín/máx), throughput
(peticiones/segundo) y distribución de códigos de estado.

Uso:
    python scripts/load_test.py --image ruta/mamografia.png
    python scripts/load_test.py --image ruta/m.dcm --requests 500 --concurrency 25
    python scripts/load_test.py --image ruta/m.png --token $MAMMOAI_TOKEN

No requiere dependencias externas (threading + urllib).
"""

from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple


# ====================================================================== #
#  Utilidades HTTP
# ====================================================================== #

def _multipart_body(
    file_path: Path,
    extra_fields: Dict[str, str],
) -> Tuple[bytes, str]:
    """Construye el cuerpo multipart y el Content-Type correspondiente."""
    boundary = f"----mammoai{uuid.uuid4().hex}"
    parts: List[bytes] = []
    for name, value in extra_fields.items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )
    data = file_path.read_bytes()
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; '
            f'filename="{file_path.name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        + data
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _send_once(
    url: str,
    body: bytes,
    content_type: str,
    token: Optional[str],
    timeout: float,
) -> Tuple[Optional[int], float, Optional[str]]:
    """Envía una petición y devuelve (estado, latencia_s, error)."""
    headers = {"Content-Type": content_type}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
            return resp.status, time.perf_counter() - start, None
    except urllib.error.HTTPError as exc:
        exc.read()
        return exc.code, time.perf_counter() - start, None
    except Exception as exc:
        return None, time.perf_counter() - start, str(exc)


def _percentile(sorted_values: List[float], pct: float) -> float:
    """Percentil lineal (método estándar numpy-compatible)."""
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (len(sorted_values) - 1) * pct / 100.0
    low = int(rank)
    high = min(low + 1, len(sorted_values) - 1)
    frac = rank - low
    return sorted_values[low] * (1.0 - frac) + sorted_values[high] * frac


# ====================================================================== #
#  Ejecución concurrente
# ====================================================================== #

def run_load_test(
    url: str,
    file_path: Path,
    n_requests: int,
    concurrency: int,
    timeout: float,
    token: Optional[str],
    extra_fields: Dict[str, str],
    show_progress: bool = True,
) -> Dict[str, object]:
    """Ejecuta la prueba y devuelve las métricas agregadas."""
    body, content_type = _multipart_body(file_path, extra_fields)
    tasks: "queue.Queue[Optional[int]]" = queue.Queue()
    for i in range(n_requests):
        tasks.put(i)
    for _ in range(concurrency):
        tasks.put(None)  # señal de fin por trabajador

    statuses: List[Optional[int]] = []
    latencies: List[float] = []
    errors: List[str] = []
    lock = threading.Lock()
    done = {"count": 0}

    def worker() -> None:
        while True:
            task = tasks.get()
            if task is None:
                tasks.task_done()
                return
            status, latency, error = _send_once(url, body, content_type, token, timeout)
            with lock:
                statuses.append(status)
                latencies.append(latency)
                if error:
                    errors.append(error)
                done["count"] += 1
                if show_progress and done["count"] % 25 == 0:
                    print(f"   {done['count']}/{n_requests} completadas...")
            tasks.task_done()

    print(f"🚀 Iniciando prueba de carga: {n_requests} peticiones "
          f"({concurrency} concurrentes) → {url}")
    start = time.perf_counter()
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(concurrency)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.perf_counter() - start

    latencies.sort()
    distribution: Dict[str, int] = {}
    for status in statuses:
        key = f"{status}" if status is not None else "ERROR"
        distribution[key] = distribution.get(key, 0) + 1

    return {
        "url": url,
        "n_requests": n_requests,
        "concurrency": concurrency,
        "elapsed": elapsed,
        "throughput": n_requests / elapsed if elapsed > 0 else 0.0,
        "latency_mean": sum(latencies) / len(latencies) if latencies else 0.0,
        "latency_min": latencies[0] if latencies else 0.0,
        "latency_max": latencies[-1] if latencies else 0.0,
        "latency_p50": _percentile(latencies, 50),
        "latency_p95": _percentile(latencies, 95),
        "latency_p99": _percentile(latencies, 99),
        "status_distribution": distribution,
        "n_errors": len(errors),
        "errors_sample": errors[:5],
    }


def _print_report(metrics: Dict[str, object]) -> None:
    dist = metrics["status_distribution"]
    print("\n" + "=" * 56)
    print("RESULTADOS DE LA PRUEBA DE CARGA")
    print("-" * 56)
    print(f"   Peticiones      : {metrics['n_requests']} "
          f"(concurrencia {metrics['concurrency']})")
    print(f"   Duración        : {metrics['elapsed']:.2f} s")
    print(f"   Throughput      : {metrics['throughput']:.2f} req/s")
    print(f"   Latencia media  : {metrics['latency_mean'] * 1000:.0f} ms")
    print(f"   Latencia mín/máx: {metrics['latency_min'] * 1000:.0f} / "
          f"{metrics['latency_max'] * 1000:.0f} ms")
    print(f"   Percentil p50   : {metrics['latency_p50'] * 1000:.0f} ms")
    print(f"   Percentil p95   : {metrics['latency_p95'] * 1000:.0f} ms")
    print(f"   Percentil p99   : {metrics['latency_p99'] * 1000:.0f} ms")
    print("   Estados HTTP    : " + ", ".join(
        f"{code}×{count}" for code, count in sorted(dist.items())
    ))
    if metrics["n_errors"]:
        print(f"   ⚠️  Errores de red : {metrics['n_errors']} "
              f"(ejemplos: {metrics['errors_sample'][0]})")
    print("=" * 56)


# ====================================================================== #
#  CLI
# ====================================================================== #

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Prueba de carga para la API REST de MammoAI (stdlib)"
    )
    parser.add_argument("--url", default="http://localhost:8000",
                        help="URL base de la API (por defecto http://localhost:8000)")
    parser.add_argument("--endpoint", default="/api/v1/analyze",
                        help="Endpoint a probar (por defecto /api/v1/analyze)")
    parser.add_argument("--image", required=True,
                        help="Imagen de mamografía (DICOM/PNG/JPG) a enviar")
    parser.add_argument("--concurrency", type=int, default=10,
                        help="Peticiones simultáneas (por defecto 10)")
    parser.add_argument("--requests", type=int, default=100,
                        help="Total de peticiones (por defecto 100)")
    parser.add_argument("--timeout", type=float, default=120.0,
                        help="Timeout por petición en segundos")
    parser.add_argument("--token", default=None,
                        help="JWT de acceso (opcional, Authorization: Bearer)")
    parser.add_argument("--gradcam", action="store_true",
                        help="Solicitar Grad-CAM en cada petición")
    parser.add_argument("--report", action="store_true",
                        help="Solicitar pre-reporte BI-RADS en cada petición")
    parser.add_argument("--no-deidentify", action="store_true",
                        help="Desactivar desidentificación DICOM en la prueba")
    parser.add_argument("--json", action="store_true",
                        help="Imprimir las métricas en JSON")
    args = parser.parse_args()

    file_path = Path(args.image)
    if not file_path.exists():
        print(f"❌ Imagen no encontrada: {file_path}")
        sys.exit(1)

    extra_fields: Dict[str, str] = {
        "laterality": "N/A",
        "gradcam": "true" if args.gradcam else "false",
        "report": "true" if args.report else "false",
        "deidentify": "false" if args.no_deidentify else "true",
    }

    metrics = run_load_test(
        url=args.url.rstrip("/") + args.endpoint,
        file_path=file_path,
        n_requests=args.requests,
        concurrency=args.concurrency,
        timeout=args.timeout,
        token=args.token,
        extra_fields=extra_fields,
    )

    if args.json:
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
    else:
        _print_report(metrics)

    # Exit code: 0 si no hubo errores de red/HTTP 5xx; 1 en caso contrario
    dist = metrics["status_distribution"]
    server_errors = sum(
        count for code, count in dist.items() if code.startswith("5")
    )
    if metrics["n_errors"] or server_errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
