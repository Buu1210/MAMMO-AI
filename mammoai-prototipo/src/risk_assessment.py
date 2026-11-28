"""
Evaluación compuesta de riesgo para MammoAI.

Combina múltiples factores clínicos en un score de riesgo 0-100:

  * Clasificación (Normal / Benigno / Maligno).
  * Densidad mamaria ACR (a, b, c, d).
  * Asimetría bilateral.
  * Patrón de calcificaciones (opcional).

Los pesos de cada factor y los rangos de niveles de riesgo se leen de
la sección ``risk_assessment`` de ``config/config.yaml``.

Uso:
    assessor = RiskAssessor(config)
    resultado = assessor.assess(classification_probs=[0.1, 0.2, 0.7],
                                density_class=2, asymmetry_score=0.35)
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import numpy as np
from loguru import logger

from src.config import Config

# ====================================================================== #
#  Constantes clínicas
# ====================================================================== #

CLASS_NAMES: List[str] = ["Normal", "Benigno", "Maligno"]
DENSITY_NAMES: List[str] = ["ACR-a", "ACR-b", "ACR-c", "ACR-d"]

# Contribución de cada clase de densidad al riesgo
# (ACR-d, tejido extremadamente denso, dificulta la detección)
DENSITY_RISK_WEIGHTS: List[float] = [0.10, 0.20, 0.35, 0.60]

# Contribución de cada clase de clasificación al riesgo
CLASS_RISK_WEIGHTS: List[float] = [0.0, 0.4, 1.0]

# Pesos por defecto de los factores compuestos (0..1, suman 1)
DEFAULT_FACTOR_WEIGHTS: Dict[str, float] = {
    "classification": 0.50,
    "density": 0.20,
    "bilateral_asymmetry": 0.20,
    "calcification_pattern": 0.10,
}

DEFAULT_RISK_LEVELS: Dict[str, List[float]] = {
    "low": [0.0, 0.3],
    "moderate": [0.3, 0.6],
    "high": [0.6, 0.8],
    "very_high": [0.8, 1.0],
}

LEVEL_LABELS: Dict[str, str] = {
    "low": "Bajo",
    "moderate": "Moderado",
    "high": "Alto",
    "very_high": "Muy Alto",
}

LEVEL_COLORS: Dict[str, str] = {
    "Bajo": "#4CAF50",
    "Moderado": "#FF9800",
    "Alto": "#F44336",
    "Muy Alto": "#B71C1C",
}


# ====================================================================== #
#  RiskAssessor
# ====================================================================== #

class RiskAssessor:
    """
    Calcula el riesgo compuesto de malignidad de un estudio mamográfico.

    El score final (0-100) es una media ponderada de los factores
    disponibles, normalizada por la suma de los pesos de los factores
    efectivamente utilizados (así el resultado es comparable aunque
    falte algún dato, p. ej. calcificaciones).

    Args:
        config: Instancia de ``Config``, diccionario de configuración
                o ``None`` (usa el singleton).
        factor_weights: Diccionario opcional que sobrescribe los pesos
                        de ``risk_assessment.weights`` / defaults.
    """

    def __init__(
        self,
        config: Optional[Any] = None,
        factor_weights: Optional[Dict[str, float]] = None,
    ) -> None:
        self.config = self._resolve_config(config)
        self.rcfg: Dict[str, Any] = self.config.risk_cfg
        self.enabled: bool = bool(self.rcfg.get("enabled", True))
        self.factor_weights: Dict[str, float] = dict(
            factor_weights
            or self.rcfg.get("weights", DEFAULT_FACTOR_WEIGHTS)
        )
        self.risk_levels: Dict[str, List[float]] = self.rcfg.get(
            "risk_levels", DEFAULT_RISK_LEVELS
        )
        self.factors_enabled: List[str] = list(
            self.rcfg.get("factors", list(self.factor_weights.keys()))
        )

        if self.enabled:
            logger.debug(
                "RiskAssessor inicializado | pesos={w} | niveles={n}",
                w=self.factor_weights,
                n=self.risk_levels,
            )

    # ------------------------------------------------------------------ #
    #  Configuración
    # ------------------------------------------------------------------ #

    @staticmethod
    def _resolve_config(config: Optional[Any]) -> Config:
        """
        Normaliza la entrada de configuración a una instancia de ``Config``.

        Args:
            config: ``Config``, diccionario o ``None``.

        Returns:
            Instancia de ``Config``.
        """
        if config is None:
            return Config()
        if isinstance(config, Config):
            return config
        if isinstance(config, dict):
            cfg = Config()
            cfg.data.update(config)
            return cfg
        raise TypeError(
            f"Tipo de configuración no soportado: {type(config).__name__}"
        )

    # ------------------------------------------------------------------ #
    #  Normalización de entradas
    # ------------------------------------------------------------------ #

    @staticmethod
    def _to_prob_vector(
        probs: Optional[Sequence[float]], n_classes: int
    ) -> Optional[np.ndarray]:
        """
        Convierte probabilidades (lista, array o dict) en vector NumPy.

        Args:
            probs: Secuencia de probabilidades o diccionario
                   ``{nombre_clase: prob}``.
            n_classes: Número esperado de clases.

        Returns:
            Vector ``float64`` de longitud ``n_classes`` o ``None``.
        """
        if probs is None:
            return None
        if isinstance(probs, dict):
            vec = np.zeros(n_classes, dtype=np.float64)
            for name, prob in probs.items():
                if name in CLASS_NAMES:
                    vec[CLASS_NAMES.index(name)] = float(prob)
                elif name in DENSITY_NAMES:
                    vec[DENSITY_NAMES.index(name)] = float(prob)
            return vec
        vec = np.asarray(probs, dtype=np.float64).reshape(-1)
        if vec.shape[0] != n_classes:
            raise ValueError(
                f"Se esperaban {n_classes} probabilidades, "
                f"recibidas {vec.shape[0]}"
            )
        total = vec.sum()
        return vec / total if total > 0 else vec

    @classmethod
    def _classification_to_probs(
        cls,
        classification: Optional[int],
        confidence: Optional[float],
    ) -> Optional[np.ndarray]:
        """
        Construye un vector de probabilidades a partir de clase + confianza.

        Args:
            classification: Índice de clase predicha (0-2).
            confidence: Confianza de la predicción (0-1).

        Returns:
            Vector de probabilidades ``(3,)`` o ``None``.
        """
        if classification is None:
            return None
        conf = float(np.clip(confidence or 0.0, 0.0, 1.0))
        probs = np.full(len(CLASS_NAMES), (1.0 - conf) / (len(CLASS_NAMES) - 1))
        probs[int(classification) % len(CLASS_NAMES)] = conf
        return probs

    # ------------------------------------------------------------------ #
    #  Factores individuales
    # ------------------------------------------------------------------ #

    @staticmethod
    def _classification_risk(probs: np.ndarray) -> float:
        """
        Riesgo derivado de la clasificación (0-1).

        P(maligno) pesa 1.0 y P(benigno) pesa 0.4 (hallazgo que requiere
        seguimiento, aunque no sea maligno).

        Args:
            probs: Vector de probabilidades ``(3,)``.

        Returns:
            Score de riesgo ``[0, 1]``.
        """
        w = np.asarray(CLASS_RISK_WEIGHTS, dtype=np.float64)
        return float(np.clip((probs * w).sum(), 0.0, 1.0))

    @staticmethod
    def _density_risk(
        density_probs: Optional[np.ndarray],
        density_class: Optional[int],
    ) -> Optional[float]:
        """
        Riesgo derivado de la densidad mamaria ACR (0-1).

        Args:
            density_probs: Vector de probabilidades ``(4,)``.
            density_class: Índice de clase de densidad (0-3).

        Returns:
            Score de riesgo ``[0, 1]`` o ``None`` si no hay dato.
        """
        w = np.asarray(DENSITY_RISK_WEIGHTS, dtype=np.float64)
        if density_probs is not None:
            return float(np.clip((density_probs * w).sum(), 0.0, 1.0))
        if density_class is not None:
            return float(w[int(density_class) % len(w)])
        return None

    # ------------------------------------------------------------------ #
    #  Evaluación principal
    # ------------------------------------------------------------------ #

    def assess(
        self,
        classification_probs: Optional[Sequence[float]] = None,
        classification: Optional[int] = None,
        confidence: Optional[float] = None,
        density_probs: Optional[Sequence[float]] = None,
        density_class: Optional[int] = None,
        asymmetry_score: Optional[float] = None,
        calcification_score: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Calcula el score compuesto de riesgo (0-100).

        Args:
            classification_probs: Probabilidades de clasificación ``(3,)``
                                 o dict ``{Normal, Benigno, Maligno}``.
            classification: Clase predicha (0-2), alternativa a las
                            probabilidades.
            confidence: Confianza de ``classification`` (0-1).
            density_probs: Probabilidades de densidad ``(4,)``.
            density_class: Clase de densidad ACR (0-3).
            asymmetry_score: Score de asimetría bilateral ``[0, 1]``
                             (de ``BilateralAnalyzer``).
            calcification_score: Score de patrón de calcificaciones ``[0, 1]``.

        Returns:
            Diccionario con ``score`` (0-100), ``normalized_score`` (0-1),
            ``level``, ``color``, ``factors`` (aportes por factor),
            ``weights``, ``details`` y ``explanation``.
        """
        if not self.enabled:
            return {
                "enabled": False,
                "score": None,
                "normalized_score": None,
                "level": None,
                "color": "#9E9E9E",
                "factors": {},
                "weights": {},
                "details": {},
                "explanation": (
                    "Evaluación de riesgo deshabilitada en la configuración."
                ),
            }

        cls_probs = self._to_prob_vector(classification_probs, len(CLASS_NAMES))
        if cls_probs is None:
            cls_probs = self._classification_to_probs(classification, confidence)
        den_probs = self._to_prob_vector(density_probs, len(DENSITY_NAMES))

        cls_risk = (
            self._classification_risk(cls_probs) if cls_probs is not None else None
        )
        den_risk = self._density_risk(den_probs, density_class)

        # Ajuste de asimetría y calcificaciones a [0, 1]
        asym = (
            float(np.clip(asymmetry_score, 0.0, 1.0))
            if asymmetry_score is not None
            else None
        )
        calc = (
            float(np.clip(calcification_score, 0.0, 1.0))
            if calcification_score is not None
            else None
        )

        factor_values: Dict[str, Optional[float]] = {
            "classification": cls_risk,
            "density": den_risk,
            "bilateral_asymmetry": asym,
            "calcification_pattern": calc,
        }

        # Media ponderada sobre los factores disponibles
        used: Dict[str, float] = {}
        total_weight = 0.0
        for name, value in factor_values.items():
            if value is None or name not in self.factor_weights:
                continue
            w = float(self.factor_weights[name])
            used[name] = value
            total_weight += w

        if total_weight <= 0:
            logger.warning("Sin factores disponibles para evaluar el riesgo")
            normalized = 0.0
        else:
            normalized = sum(
                self.factor_weights[name] * value for name, value in used.items()
            ) / total_weight
        normalized = float(np.clip(normalized, 0.0, 1.0))
        score = round(normalized * 100.0, 1)
        level, color = self.get_level(normalized)

        details: Dict[str, Any] = {}
        if cls_probs is not None:
            details["class_probabilities"] = {
                name: round(float(p), 4) for name, p in zip(CLASS_NAMES, cls_probs)
            }
            details["predicted_class"] = int(cls_probs.argmax())
        if den_probs is not None:
            details["density_probabilities"] = {
                name: round(float(p), 4)
                for name, p in zip(DENSITY_NAMES, den_probs)
            }
            details["predicted_density"] = int(den_probs.argmax())
        elif density_class is not None:
            details["predicted_density"] = int(density_class)

        result = {
            "enabled": True,
            "score": score,
            "normalized_score": round(normalized, 4),
            "level": level,
            "color": color,
            "factors": {k: round(v, 4) for k, v in used.items()},
            "weights": {
                k: float(self.factor_weights[k]) for k in used
            },
            "details": details,
            "explanation": self.explain(
                {
                    "score": score,
                    "normalized_score": normalized,
                    "level": level,
                    "factors": used,
                }
            ),
        }
        logger.info(
            "Riesgo compuesto: {s}/100 ({l}) | factores={f}",
            s=score,
            l=level,
            f=result["factors"],
        )
        return result

    # ------------------------------------------------------------------ #
    #  Integración con la salida del modelo
    # ------------------------------------------------------------------ #

    def assess_from_model_output(
        self,
        outputs: Dict[str, Any],
        asymmetry_score: float = 0.0,
        calcification_score: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Evalúa el riesgo a partir del diccionario de salida del modelo.

        Args:
            outputs: Salida de ``MammoAIModel.forward`` (logits de
                     ``classification`` y ``density``) o dict con claves
                     ``classification_probs`` / ``density_probs``.
            asymmetry_score: Score de asimetría bilateral ``[0, 1]``.
            calcification_score: Score de calcificaciones opcional.

        Returns:
            Diccionario de evaluación de riesgo (ver ``assess``).
        """
        cls_probs = outputs.get("classification_probs")
        den_probs = outputs.get("density_probs")

        if cls_probs is None or den_probs is None:
            try:
                import torch.nn.functional as F
            except ImportError as exc:  # pragma: no cover
                raise ImportError(
                    "PyTorch es necesario para convertir logits del modelo"
                ) from exc

            if cls_probs is None and "classification" in outputs:
                cls_probs = F.softmax(outputs["classification"], dim=1)[0]
            if den_probs is None and "density" in outputs:
                den_probs = F.softmax(outputs["density"], dim=1)[0]

        cls_probs = (
            cls_probs.detach().cpu().numpy()
            if hasattr(cls_probs, "detach")
            else cls_probs
        )
        den_probs = (
            den_probs.detach().cpu().numpy()
            if hasattr(den_probs, "detach")
            else den_probs
        )

        return self.assess(
            classification_probs=cls_probs,
            density_probs=den_probs,
            asymmetry_score=asymmetry_score,
            calcification_score=calcification_score,
        )

    # ------------------------------------------------------------------ #
    #  Niveles y explicación
    # ------------------------------------------------------------------ #

    def get_level(self, score01: float) -> Tuple[str, str]:
        """
        Asigna un nivel de riesgo a un score normalizado ``[0, 1]``.

        Args:
            score01: Score normalizado entre 0 y 1.

        Returns:
            Tupla ``(etiqueta, color_hex)``.
        """
        score01 = float(np.clip(score01, 0.0, 1.0))
        for key in ("low", "moderate", "high", "very_high"):
            rng = self.risk_levels.get(key)
            if rng and rng[0] <= score01 < rng[1]:
                label = LEVEL_LABELS.get(key, key)
                return label, LEVEL_COLORS.get(label, "#9E9E9E")
        return "Muy Alto", LEVEL_COLORS["Muy Alto"]

    @staticmethod
    def explain(assessment: Dict[str, Any]) -> str:
        """
        Genera una explicación en lenguaje llano del score de riesgo.

        Args:
            assessment: Resultado de ``assess`` (o subconjunto con
                        ``score``, ``level`` y ``factors``).

        Returns:
            Texto explicativo en español.
        """
        score = assessment.get("score", 0.0) or 0.0
        level = assessment.get("level", "Desconocido")
        factors = assessment.get("factors", {})
        parts = [f"Riesgo compuesto {level}: {score:.1f}/100."]
        if "classification" in factors:
            parts.append(
                f"Clasificación contribuye {factors['classification'] * 100:.0f}%."
            )
        if "density" in factors:
            parts.append(
                f"Densidad mamaria contribuye {factors['density'] * 100:.0f}%."
            )
        if "bilateral_asymmetry" in factors:
            parts.append(
                f"Asimetría bilateral contribuye "
                f"{factors['bilateral_asymmetry'] * 100:.0f}%."
            )
        if "calcification_pattern" in factors:
            parts.append(
                f"Calcificaciones contribuyen "
                f"{factors['calcification_pattern'] * 100:.0f}%."
            )
        return " ".join(parts)

    # ------------------------------------------------------------------ #
    #  Modo demo
    # ------------------------------------------------------------------ #

    def demo_assessment(self, seed: Optional[int] = None) -> Dict[str, Any]:
        """
        Genera una evaluación simulada para el modo demo.

        Args:
            seed: Semilla para reproducibilidad.

        Returns:
            Resultado de ``assess`` con factores simulados plausibles.
        """
        rng = np.random.default_rng(seed)
        cls_probs = rng.dirichlet([3.0, 3.0, 2.0])
        density_class = int(rng.integers(0, len(DENSITY_NAMES)))
        asymmetry = float(rng.uniform(0.05, 0.45))
        return self.assess(
            classification_probs=cls_probs,
            density_class=density_class,
            asymmetry_score=asymmetry,
        )


# ====================================================================== #
#  Función de conveniencia
# ====================================================================== #

def compute_risk_score(
    classification_probs: Optional[Sequence[float]] = None,
    density_probs: Optional[Sequence[float]] = None,
    density_class: Optional[int] = None,
    asymmetry_score: Optional[float] = None,
    calcification_score: Optional[float] = None,
    config: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Función de conveniencia: score de riesgo con configuración por defecto.

    Args:
        classification_probs: Probabilidades de clasificación ``(3,)``.
        density_probs: Probabilidades de densidad ``(4,)``.
        density_class: Clase de densidad (0-3).
        asymmetry_score: Asimetría bilateral ``[0, 1]``.
        calcification_score: Calcificaciones ``[0, 1]``.
        config: Configuración opcional.

    Returns:
        Diccionario de evaluación de riesgo (ver ``RiskAssessor.assess``).
    """
    return RiskAssessor(config).assess(
        classification_probs=classification_probs,
        density_probs=density_probs,
        density_class=density_class,
        asymmetry_score=asymmetry_score,
        calcification_score=calcification_score,
    )
