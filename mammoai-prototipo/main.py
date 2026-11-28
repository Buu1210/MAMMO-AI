"""
MammoAI - Script principal de ejecución
=======================================

Punto de entrada unificado para todas las operaciones del sistema.

Uso:
    python main.py preprocess    # Preprocesar imágenes
    python main.py train         # Entrenar modelo
    python main.py evaluate      # Evaluar modelo
    python main.py analyze       # Analizar una imagen
    python main.py webapp        # Iniciar aplicación web
    python main.py api           # Iniciar API REST
    python main.py dicom         # Servidor DICOM C-STORE (PACS)
    python main.py demo          # Ejecutar demo completo
"""

import sys
import argparse
from pathlib import Path

# Agregar el directorio raíz al path
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))


def cmd_preprocess(args):
    """Ejecuta el pipeline de preprocesamiento por lotes."""
    from src.preprocessing import batch_preprocess
    from src.config import get_config
    
    config = get_config()
    input_dir = Path(args.input) if args.input else config.get_path("data_raw")
    output_dir = Path(args.output) if args.output else config.get_path("data_processed")
    
    print("🔧 Iniciando preprocesamiento...")
    print(f"   Entrada: {input_dir}")
    print(f"   Salida : {output_dir}")
    stats = batch_preprocess(input_dir, output_dir, config=config)
    print("✅ Preprocesamiento completado.")
    print(
        f"   Procesadas: {stats['processed']} | "
        f"Fallidas: {stats['failed']} | Omitidas: {stats['skipped']}"
    )


def cmd_train(args):
    """Ejecuta el entrenamiento del modelo."""
    from src.train import Trainer
    from src.config import get_config
    
    config = get_config(args.config)
    trainer = Trainer(config, resume_from=args.resume)
    
    print("🧠 Iniciando entrenamiento...")
    trainer.fit()
    print("✅ Entrenamiento completado.")


def cmd_evaluate(args):
    """Ejecuta la evaluación del modelo."""
    from src.evaluate import Evaluator
    from src.config import get_config
    
    config = get_config()
    evaluator = Evaluator(config, model_path=args.model)
    
    print("📊 Iniciando evaluación...")
    results = evaluator.evaluate()
    evaluator.print_report(results)
    print("✅ Evaluación completada.")


def _save_rgb(image_rgb, path: Path) -> None:
    """
    Guarda una imagen RGB uint8 como PNG.

    Usa ``cv2.imencode`` + ``tofile`` para evitar fallos de ``cv2.imwrite``
    con rutas no ASCII en Windows.
    """
    import cv2

    ok, buf = cv2.imencode(".png", cv2.cvtColor(image_rgb, cv2.COLOR_RGB2BGR))
    if not ok:
        raise IOError(f"No se pudo codificar la imagen: {path}")
    buf.tofile(str(path))


def cmd_analyze(args):
    """Analiza una imagen individual: inferencia, Grad-CAM y reporte BI-RADS."""
    from src.config import get_config
    from src.preprocessing import preprocess_image
    from src.dicom_handler import read_dicom_image
    from src.model import get_model, load_checkpoint
    from src.gradcam import GradCAMVisualizer
    from src.report_generator import ReportGenerator
    from src.utils import setup_logging

    import numpy as np
    import torch

    setup_logging()
    config = get_config()
    image_path = Path(args.image)

    if not image_path.exists():
        print(f"❌ Imagen no encontrada: {image_path}")
        sys.exit(1)

    print(f"🔬 Analizando: {image_path}")
    print("-" * 50)

    # Metadatos DICOM (lateralidad y vista) cuando aplique
    laterality = "N/A"
    view = None
    if image_path.suffix.lower() in (".dcm", ".dicom"):
        try:
            _, metadata = read_dicom_image(image_path)
            if metadata.laterality:
                laterality = (
                    "Izquierda" if metadata.laterality.upper() == "L" else "Derecha"
                )
            view = metadata.view
            print(f"📄 DICOM: lateralidad={laterality}, vista={view or 'N/D'}")
        except Exception as exc:
            print(f"⚠️  No se pudieron leer los metadatos DICOM: {exc}")
    else:
        # PNG/JPG del dataset: lateralidad desde los metadatos publicados
        # por CBIS-DDSM (dicom_info.csv). Mini-MIAS queda como N/A.
        try:
            from src.metadata_lookup import lookup_laterality

            lat = lookup_laterality(image_path)
            if lat:
                laterality = "Izquierda" if lat == "L" else "Derecha"
        except Exception as exc:
            print(f"⚠️  No se pudo consultar la lateralidad: {exc}")

    # Cargar modelo (o entrar en modo demo)
    model = get_model(config)
    model_path = (
        Path(args.model) if args.model
        else config.get_path("models") / "best_model.pth"
    )

    if model_path.exists():
        load_checkpoint(model_path, model=model, device=config.device)
        model.to(config.device)
        model.eval()
        print("✅ Modelo cargado")
        demo_mode = False
    else:
        print("⚠️  MODO DEMO: No se encontró modelo entrenado.")
        print(f"   Esperado en: {model_path}")
        demo_mode = True

    # Preprocesar: (H, W, 3) float32 en [0, 1], sin normalización ImageNet
    processed = preprocess_image(image_path, config=config)
    print("✅ Imagen preprocesada")

    class_names = ["Normal", "Benigno", "Maligno"]
    density_names = ["ACR-a", "ACR-b", "ACR-c", "ACR-d"]
    heatmap_path = None
    overlay_path = None

    if not demo_mode:
        # Normalización ImageNet + inferencia
        pp = config.preprocessing_cfg
        mean = np.asarray(
            pp.get("normalize_mean", [0.485, 0.456, 0.406]), dtype=np.float32
        )
        std = np.asarray(
            pp.get("normalize_std", [0.229, 0.224, 0.225]), dtype=np.float32
        )
        tensor = torch.from_numpy(
            ((processed - mean) / std).transpose(2, 0, 1)
        ).unsqueeze(0).to(config.device)

        with torch.no_grad():
            outputs = model(tensor)

        probs = torch.softmax(outputs["classification"], dim=1)[0].cpu().numpy()
        density_probs = torch.softmax(outputs["density"], dim=1)[0].cpu().numpy()
        prediction = int(np.argmax(probs))
        confidence = float(probs[prediction])
        density = int(np.argmax(density_probs))
        class_probabilities = {
            name: round(float(p), 4) for name, p in zip(class_names, probs)
        }

        # Grad-CAM sobre la clase predicha
        visualizer = GradCAMVisualizer(model, config)
        views = visualizer.visualize(processed)
        visualizer.remove_hooks()

        out_dir = config.get_path("heatmaps")
        out_dir.mkdir(parents=True, exist_ok=True)
        heatmap_path = out_dir / f"{image_path.stem}_heatmap.png"
        overlay_path = out_dir / f"{image_path.stem}_overlay.png"
        _save_rgb(views["heatmap"], heatmap_path)
        _save_rgb(views["overlay"], overlay_path)
        print(f"🔥 Mapa de calor: {heatmap_path}")
        print(f"🔥 Superposición: {overlay_path}")
    else:
        # Predicciones simuladas para demostración
        rng = np.random.default_rng()
        prediction = int(rng.integers(0, 3))
        confidence = float(rng.uniform(0.6, 0.98))
        density = int(rng.integers(0, 4))
        probs = np.full(3, (1.0 - confidence) / 2.0)
        probs[prediction] = confidence
        class_probabilities = {
            name: round(float(p), 4) for name, p in zip(class_names, probs)
        }
        print("   Usando predicciones simuladas para demostración.")

    # Puntuación de riesgo compuesta: malignidad + densidad
    risk_score = (
        0.70 * class_probabilities.get("Maligno", 0.0) + 0.30 * (density / 3.0)
    )

    # Generar reporte clínico (BI-RADS + recomendaciones + PDF)
    report_gen = ReportGenerator()
    report = report_gen.generate_report(
        prediction=prediction,
        confidence=confidence,
        heatmap_path=str(heatmap_path) if heatmap_path else None,
        density=density,
        risk_score=risk_score,
        original_image_path=str(image_path),
        overlay_path=str(overlay_path) if overlay_path else None,
        patient_id="ANON-CLI",
        laterality=laterality,
        class_probabilities=class_probabilities,
        is_demo=demo_mode,
    )
    report_path = report_gen.generate_pdf(report)
    print(f"📋 Reporte generado: {report_path}")

    print("\n" + "=" * 50)
    print("RESULTADO DEL ANÁLISIS")
    print("-" * 50)
    print(
        f"   Clasificación : {class_names[prediction]} "
        f"({confidence:.1%} de confianza)"
    )
    print(f"   Densidad ACR  : {density_names[density]}")
    print(f"   BI-RADS       : {report.birads_category}")
    print(f"   Riesgo        : {report.risk_level} ({risk_score:.2f})")
    lateralidad_txt = f"   Lateralidad   : {laterality}"
    if view:
        lateralidad_txt += f" | Vista: {view}"
    print(lateralidad_txt)
    print("=" * 50)
    print("✅ Análisis completado")


def cmd_webapp(args):
    """Inicia la aplicación web Streamlit."""
    import subprocess
    
    port = args.port or 8501
    print(f"🌐 Iniciando MammoAI Web App en puerto {port}...")
    print(f"   Abrir en navegador: http://localhost:{port}")
    
    subprocess.run([
        sys.executable, "-m", "streamlit", "run",
        str(PROJECT_ROOT / "app" / "streamlit_app.py"),
        "--server.port", str(port),
        "--server.headless", "true",
        "--theme.primaryColor", "#0ea5e9",
        "--theme.backgroundColor", "#0f172a",
        "--theme.secondaryBackgroundColor", "#1e293b",
        "--theme.textColor", "#e2e8f0",
    ])


def cmd_api(args):
    """Inicia la API REST FastAPI."""
    import subprocess
    
    port = args.port or 8000
    print(f"⚡ Iniciando MammoAI API en puerto {port}...")
    print(f"   Documentación: http://localhost:{port}/docs")
    
    subprocess.run([
        sys.executable, "-m", "uvicorn",
        "app.api:app",
        "--host", "0.0.0.0",
        "--port", str(port),
        "--reload"
    ])


def cmd_dicom(args):
    """Inicia el servidor DICOM C-STORE SCP (recepción desde PACS)."""
    from src.dicom_server import run_server

    print("🏥 Iniciando servidor DICOM C-STORE (MammoAI)...")
    print("   Configura un PACS o modalidad para enviar estudios a este AE.")
    print("   Detener con Ctrl+C.")

    run_server(ae_title=args.ae_title, host=args.host, port=args.port)


def cmd_demo(args):
    """Ejecuta una demostración completa del sistema."""
    print("🏥 MammoAI - Demostración del Sistema")
    print("=" * 60)
    print("""
    Este demo muestra las capacidades del sistema:
    
    1. 📥 Verificar datasets disponibles
    2. 🔧 Preprocesar imagen de ejemplo
    3. 🧠 Ejecutar clasificación (modo demo si no hay modelo)
    4. 🔥 Generar mapa de calor
    5. 📋 Crear pre-reporte BI-RADS
    6. 📊 Mostrar evaluación de riesgo
    
    Para ejecutar el demo completo, primero descarga un dataset:
        python scripts/download_dataset.py --dataset cbis-ddsm
    
    Para iniciar la interfaz web (funciona en modo demo):
        python main.py webapp
    """)
    
    # Verificar estado del sistema
    print("📋 Estado del Sistema:")
    print("-" * 40)
    
    # Verificar GPU
    try:
        import torch
        if torch.cuda.is_available():
            gpu_name = torch.cuda.get_device_name(0)
            vram = torch.cuda.get_device_properties(0).total_memory / 1e9
            print(f"   ✅ GPU: {gpu_name} ({vram:.1f} GB VRAM)")
        else:
            print("   ⚠️  GPU: No disponible (se usará CPU)")
    except ImportError:
        print("   ❌ PyTorch no instalado")
    
    # Verificar datasets
    data_raw = PROJECT_ROOT / "data" / "raw"
    if data_raw.exists() and any(data_raw.iterdir()):
        datasets = [d.name for d in data_raw.iterdir() if d.is_dir()]
        print(f"   ✅ Datasets: {', '.join(datasets)}")
    else:
        print("   ⚠️  Datasets: No descargados")
    
    # Verificar modelo
    model_dir = PROJECT_ROOT / "models"
    if model_dir.exists() and list(model_dir.glob("*.pth")):
        models = [m.name for m in model_dir.glob("*.pth")]
        print(f"   ✅ Modelos: {', '.join(models)}")
    else:
        print("   ⚠️  Modelos: No entrenados (modo demo disponible)")
    
    # Verificar dependencias
    required = ["torch", "timm", "streamlit", "fastapi", "albumentations"]
    for pkg in required:
        try:
            __import__(pkg)
            print(f"   ✅ {pkg}: Instalado")
        except ImportError:
            print(f"   ❌ {pkg}: No instalado")
    
    print("\n" + "=" * 60)
    print("💡 Ejecuta 'python main.py webapp' para iniciar la interfaz web")
    print("   La app funciona en modo demo sin modelo entrenado.")


def main():
    """Punto de entrada principal."""
    from src.utils import ensure_console_utf8

    ensure_console_utf8()

    parser = argparse.ArgumentParser(
        description="🏥 MammoAI - Sistema de IA para Análisis de Mamografías",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Comandos disponibles:
    preprocess   Preprocesar imágenes del dataset
    train        Entrenar el modelo EfficientNet-B3
    evaluate     Evaluar el modelo con métricas clínicas
    analyze      Analizar una imagen individual
    webapp       Iniciar interfaz web (Streamlit)
    api          Iniciar API REST (FastAPI)
    dicom        Servidor DICOM C-STORE (recepción desde PACS)
    demo         Ejecutar demostración del sistema

Ejemplo de flujo completo:
    python main.py demo                              # Ver estado del sistema
    python scripts/download_dataset.py --all          # Descargar datasets
    python main.py preprocess --input data/raw        # Preprocesar
    python main.py train                              # Entrenar
    python main.py evaluate                           # Evaluar
    python main.py webapp                             # Iniciar app web
        """
    )
    
    subparsers = parser.add_subparsers(dest="command", help="Comando a ejecutar")
    
    # Preprocess
    p_preprocess = subparsers.add_parser("preprocess", help="Preprocesar imágenes")
    p_preprocess.add_argument("--input", help="Directorio de entrada")
    p_preprocess.add_argument("--output", help="Directorio de salida")
    
    # Train
    p_train = subparsers.add_parser("train", help="Entrenar modelo")
    p_train.add_argument("--config", default="config/config.yaml", help="Archivo de configuración")
    p_train.add_argument("--resume", help="Checkpoint para continuar entrenamiento")
    
    # Evaluate
    p_evaluate = subparsers.add_parser("evaluate", help="Evaluar modelo")
    p_evaluate.add_argument("--model", default="models/best_model.pth", help="Ruta al modelo")
    
    # Analyze
    p_analyze = subparsers.add_parser("analyze", help="Analizar una imagen")
    p_analyze.add_argument("image", help="Ruta a la imagen de mamografía")
    p_analyze.add_argument("--model", help="Ruta al modelo (opcional)")
    
    # Webapp
    p_webapp = subparsers.add_parser("webapp", help="Iniciar app web")
    p_webapp.add_argument("--port", type=int, default=8501, help="Puerto")
    
    # API
    p_api = subparsers.add_parser("api", help="Iniciar API REST")
    p_api.add_argument("--port", type=int, default=8000, help="Puerto")
    
    # DICOM C-STORE
    p_dicom = subparsers.add_parser("dicom", help="Servidor DICOM C-STORE")
    p_dicom.add_argument("--ae-title", default=None, help="Título AE (por defecto MAMMOAI)")
    p_dicom.add_argument("--host", default=None, help="Interfaz de escucha")
    p_dicom.add_argument("--port", type=int, default=None, help="Puerto (por defecto 4242)")
    
    # Demo
    subparsers.add_parser("demo", help="Ejecutar demo")
    
    args = parser.parse_args()
    
    if args.command is None:
        parser.print_help()
        sys.exit(0)
    
    commands = {
        "preprocess": cmd_preprocess,
        "train": cmd_train,
        "evaluate": cmd_evaluate,
        "analyze": cmd_analyze,
        "webapp": cmd_webapp,
        "api": cmd_api,
        "dicom": cmd_dicom,
        "demo": cmd_demo,
    }
    
    commands[args.command](args)


if __name__ == "__main__":
    main()
