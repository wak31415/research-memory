"""Evaluation entrypoint. Mirrors train.py — thin wrapper, real logic in src/."""
import logging

import hydra
from omegaconf import DictConfig, OmegaConf

log = logging.getLogger(__name__)


@hydra.main(version_base=None, config_path="../configs", config_name="config")
def main(cfg: DictConfig) -> None:
    log.info("Config:\n%s", OmegaConf.to_yaml(cfg))
    # TODO: import from {{package_name}} and dispatch.


if __name__ == "__main__":
    main()
