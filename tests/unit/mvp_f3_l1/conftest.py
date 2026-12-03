import pytest

from pit_research_lab.evaluation.walk_forward import fit, training_set
from pit_research_lab.evaluation.walk_forward_contracts import FOLDS, Protocol
from pit_research_lab.research.panel import load_synthetic_panel


@pytest.fixture(scope="session")
def panel():
    return load_synthetic_panel()


@pytest.fixture(scope="session")
def protocol():
    return Protocol()


@pytest.fixture(scope="session")
def training(panel, protocol):
    return training_set(panel, FOLDS[0], protocol)


@pytest.fixture(scope="session")
def state(training, protocol):
    return fit(training, protocol)
