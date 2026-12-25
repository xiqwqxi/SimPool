"""Keep diagnostic Player sessions separate from normal runs and rewind."""

import json
import os
import unittest
from unittest.mock import patch

from arkrogue.core.contracts import SCHEMAS, validate
from arkrogue.core.errors import DomainError
from arkrogue.experiments.replay import configure_scout


class ScoutTests(unittest.TestCase):
    def setUp(self):
        scope = patch.dict(
            os.environ, ARKROGUE_SCOUT_AT="23", ARKROGUE_SCOUT_TILES="22"
        )
        scope.start()
        self.addCleanup(scope.stop)
        self.plan = {"actions": [{"at": 24}]}

    def assert_clean(self):
        for name in ("ARKROGUE_SCOUT_AT", "ARKROGUE_SCOUT_TILES"):
            self.assertNotIn(name, os.environ)

    def test_ordinary_and_rewind_clear_inherited_state(self):
        configure_scout([self.plan], None, 60, None)
        self.assert_clean()
        configure_scout([self.plan], 24, 60, None, tiles=[28, 14, 28])
        self.assertEqual(os.environ["ARKROGUE_SCOUT_AT"], "24")
        self.assertEqual(os.environ["ARKROGUE_SCOUT_TILES"], "14,28")
        configure_scout([self.plan], None, 60, 80)
        self.assert_clean()

    def test_passive_has_no_boundary(self):
        configure_scout([self.plan], None, 26, None, passive=True)
        self.assertEqual(os.environ["ARKROGUE_SCOUT_AT"], "passive")
        self.assertNotIn("ARKROGUE_SCOUT_TILES", os.environ)

    def test_bad_configuration_stops_before_launch(self):
        plan = self.plan
        for cases, at, through, rewind, extra in (
            ([plan, plan], 24, 60, None, {}),
            ([], 24, 60, None, {}),
            ([dict(plan, save_at=25)], 24, 60, None, {}),
            ([dict(plan, resume={})], 24, 60, None, {}),
            ([plan], 23, 60, None, {}),
            ([plan], 24, 25, None, {}),
            ([plan], 24, 60, 62, {}),
            ([plan], 24, 60, None, dict(passive=True)),
            ([plan], None, 60, 61, dict(passive=True)),
            ([plan], None, 60, None, dict(tiles=[26])),
            ([plan], 24, 60, None, dict(tiles=[61])),
            ([plan], 24, 600, None, dict(tiles=list(range(513)))),
            ([plan], True, 60, None, {}),
            ([plan], None, 24, None, dict(passive=True)),
        ):
            with self.subTest(at=at, through=through, rewind=rewind):
                with self.assertRaises(ValueError):
                    configure_scout(cases, at, through, rewind, **extra)
                self.assert_clean()

    def test_result_cannot_claim_success_or_enable_scoring(self):
        sample = json.loads((SCHEMAS / "player/examples.json").read_bytes())[
            "session-result"
        ]
        name = "player/session-result.schema.json"
        validate(name, sample)
        receipt = dict(
            at=24, applied=True, engine_stop="finished", certification_eligible=False
        )
        experiment = dict(sample, outcome="user_ended", scout=receipt)
        validate(name, experiment)
        validate(name, dict(experiment, scout=dict(receipt, at=None, applied=False)))
        for bad in (
            dict(experiment, outcome="win"),
            dict(experiment, outcome="lose"),
            dict(experiment, scout=dict(receipt, at=None)),
            dict(experiment, scout=dict(receipt, certification_eligible=True)),
            dict(experiment, scout=dict(receipt, engine_stop="win")),
        ):
            with self.assertRaises(DomainError):
                validate(name, bad)
