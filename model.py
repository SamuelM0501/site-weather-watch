"""Self-correcting forecast models.

The raw Open-Meteo forecast is a good global model, but it carries local,
time-varying biases (coastal fog, cold-air pooling in the Fraser Valley,
outflow winds in the canyon...). We learn those biases online:

* Temperature & wind: recursive least squares (RLS) with a forgetting factor
  predicts the forecast *error* from: time of day, the error the forecast is
  making right now, and the forecast value itself. The corrected forecast is
  raw + predicted error. Every new observation updates the weights, and the
  forgetting factor lets the model adapt when the weather regime changes.

* Precipitation: online logistic calibration of the forecast probability,
  also using whether it is raining right now. Updated by stochastic gradient
  descent every time an observation arrives.

Both models start as "do nothing" (corrected == raw), so any improvement on
the dashboard is learned purely from the data that has arrived since.
"""
import json
import math

import numpy as np


class RLSCorrector:
    def __init__(self, dim, lam=0.999, delta=0.1, scale=10.0):
        self.dim, self.lam, self.scale = dim, lam, scale
        self.theta = np.zeros(dim)
        self.P = np.eye(dim) * delta
        self.n = 0

    @staticmethod
    def features(raw, local_hour, lead, err_now, scale):
        ang = 2 * math.pi * local_hour / 24
        decay = math.exp(-lead / 4)
        return [1.0, math.sin(ang), math.cos(ang), err_now, err_now * decay, raw / scale]

    def predict_error(self, x):
        return float(np.dot(self.theta, np.asarray(x)))

    def update(self, x, err):
        x = np.asarray(x, dtype=float)
        Px = self.P @ x
        k = Px / (self.lam + x @ Px)
        self.theta = self.theta + k * (err - x @ self.theta)
        self.P = (self.P - np.outer(k, Px)) / self.lam
        self.n += 1

    def params(self):
        names = ["bias", "sin_hour", "cos_hour", "err_now", "err_now_decay", "raw_level"]
        return {n: round(float(v), 4) for n, v in zip(names, self.theta)}

    def to_dict(self):
        return {"type": "rls", "dim": self.dim, "lam": self.lam, "scale": self.scale,
                "theta": self.theta.tolist(), "P": self.P.tolist(), "n": self.n}

    @classmethod
    def from_dict(cls, d):
        m = cls(d["dim"], d["lam"], scale=d["scale"])
        m.theta, m.P, m.n = np.array(d["theta"]), np.array(d["P"]), d["n"]
        return m


def _logit(p):
    p = min(max(p, 0.01), 0.99)
    return math.log(p / (1 - p))


class RainCalibrator:
    def __init__(self, lr=0.005):
        self.w = np.array([0.0, 1.0, 0.0])  # starts identical to the raw probability
        self.lr = lr
        self.n = 0

    @staticmethod
    def features(raw_p, raining_now, lead):
        return [1.0, _logit(raw_p), float(raining_now) * math.exp(-lead / 3)]

    def predict(self, x):
        z = float(np.dot(self.w, np.asarray(x)))
        return 1 / (1 + math.exp(-z))

    def update(self, x, y):
        x = np.asarray(x, dtype=float)
        q = self.predict(x)
        self.w = self.w + self.lr * (y - q) * x
        self.n += 1

    def params(self):
        return {n: round(float(v), 4) for n, v in zip(["bias", "raw_logit_weight", "raining_now"], self.w)}

    def to_dict(self):
        return {"type": "rain", "w": self.w.tolist(), "lr": self.lr, "n": self.n}

    @classmethod
    def from_dict(cls, d):
        m = cls(d["lr"])
        m.w, m.n = np.array(d["w"]), d["n"]
        return m


def new_models():
    return {"temp": RLSCorrector(6, scale=10.0), "wind": RLSCorrector(6, scale=20.0), "rain": RainCalibrator()}


def dump_models(models):
    return json.dumps({k: m.to_dict() for k, m in models.items()})


def load_models(s):
    if not s:
        return new_models()
    d = json.loads(s)
    return {k: (RainCalibrator.from_dict(v) if v["type"] == "rain" else RLSCorrector.from_dict(v)) for k, v in d.items()}
