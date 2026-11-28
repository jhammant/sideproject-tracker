"""The runner's decisions, as pure functions: why an engine failed, whether another may take the run over, which
engine is next, and what each engine is handed. No network, no model, no site.

    python3 -m pytest agent/tests -q        or        python3 -m unittest discover -s agent/tests
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run  # noqa: E402

# Lines as the CLIs really wrote them on 20 Nov 2026 (shortened), so the readers are tested against the real shape.
CLAUDE_OK = "\n".join(json.dumps(line) for line in [
    {"type": "system", "subtype": "init", "model": "claude-opus-5-5"},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"command": "echo hi"}}]}},
    {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "rateLimitType": "seven_day",
                                                     "unifiedWindows": {"seven_day": {"utilization": 0.71,
                                                                                      "status": "allowed"}}}},
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}},
    {"type": "result", "subtype": "success", "is_error": False, "num_turns": 3, "total_cost_usd": 0.0614,
     "result": "done", "modelUsage": {"claude-opus-5-5": {"costUSD": 0.0614, "costBasis": "list"}}},
])
CLAUDE_401 = "\n".join(json.dumps(line) for line in [
    {"type": "system", "subtype": "init"},
    {"type": "assistant", "error": "authentication_failed", "message": {"content": [
        {"type": "text", "text": "Failed to authenticate. API Error: 401 OAuth access token is invalid."}]}},
    {"type": "result", "subtype": "success", "is_error": True, "num_turns": 1, "total_cost_usd": 0,
     "api_error_status": 401, "result": "Failed to authenticate. API Error: 401 OAuth access token is invalid."},
])
DEEPSEEK_OK = "\n".join(json.dumps(line) for line in [
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"command": "echo hi"}}]}},
    {"type": "result", "subtype": "success", "is_error": False, "num_turns": 3, "total_cost_usd": 0.0714,
     "result": "done", "modelUsage": {"deepseek-v4-pro": {"costUSD": 0.0714, "costBasis": "unknown"}}},
])
CODEX_OK = "\n".join(json.dumps(line) for line in [
    {"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"},
    {"type": "item.completed", "item": {"type": "command_execution", "command": "echo hi", "exit_code": 0}},
    {"type": "item.completed", "item": {"type": "agent_message", "text": "done"}},
    {"type": "turn.completed", "usage": {"input_tokens": 41212, "output_tokens": 100}},
])
CODEX_401 = "\n".join(json.dumps(line) for line in [
    {"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"},
    {"type": "error", "message": "Reconnecting... 5/5 (unexpected status 401 Unauthorized: Missing bearer or basic "
                                 "authentication in header, url: wss://api.openai.com/v1/responses)"},
])
KIMI_OK = "\n".join(json.dumps(line) for line in [
    {"role": "meta", "type": "system.version", "version": "2.3.3"},
    {"role": "assistant", "tool_calls": [{"type": "function", "function": {"name": "Bash"}},
                                         {"type": "function", "function": {"name": "Bash"}}]},
    {"role": "tool", "tool_call_id": "a", "content": "hi"},
    {"role": "assistant", "content": "done"},
])
KIMI_NO_LOGIN = ("error: failed to run prompt: No model configured. Run `kimi` and use /login to sign in, then "
                 "retry; or set default_model in config.toml.")


def failed(text="", **fields):
    return run.Outcome(ok=False, returncode=1, error_text=text, **{"seconds": 300.0, "tool_calls": 0, **fields})


class ClassifyFailure(unittest.TestCase):
    def test_refused_claude_token_is_an_auth_failure(self):
        # Arrange
        outcome = run.read_claude(CLAUDE_401, "", 1)
        # Act
        kind, why = run.classify_failure(outcome)
        # Assert
        self.assertEqual(kind, "auth")
        self.assertIn("401", why)

    def test_codex_without_a_login_is_an_auth_failure(self):
        outcome = run.read_codex(CODEX_401, "", 1)

        kind, _ = run.classify_failure(outcome)

        self.assertEqual(kind, "auth")

    def test_kimi_without_a_login_is_an_auth_failure(self):
        outcome = run.read_kimi('{"role":"meta","type":"system.version"}', KIMI_NO_LOGIN, 1)

        kind, _ = run.classify_failure(outcome)

        self.assertEqual(kind, "auth")

    def test_usage_limits_and_spent_balances_are_quota(self):
        for text in ("Claude AI usage limit reached|1795446000", "You've hit your weekly limit",
                     "exceeded your current quota, please check your plan", "Insufficient Balance",
                     "API Error: 402 payment required"):
            with self.subTest(text=text):
                outcome = failed(text)

                kind, _ = run.classify_failure(outcome)

                self.assertEqual(kind, "quota")

    def test_a_refused_rate_limit_reading_is_quota_even_without_words(self):
        outcome = failed("something odd", rate_limit={"status": "rejected", "unifiedWindows": {}})

        kind, _ = run.classify_failure(outcome)

        self.assertEqual(kind, "quota")

    def test_429_is_a_rate_limit(self):
        outcome = failed("API Error: 429 too many requests")

        kind, _ = run.classify_failure(outcome)

        self.assertEqual(kind, "rate_limit")

    def test_overloaded_model_by_status_or_by_words(self):
        for outcome in (failed("", api_status=529), failed("Overloaded"), failed("503 Service Unavailable")):
            with self.subTest(outcome=outcome):
                kind, _ = run.classify_failure(outcome)

                self.assertEqual(kind, "overloaded")

    def test_missing_cli_is_not_installed(self):
        outcome = run.Outcome(returncode=127, error_text="codex is not installed")

        kind, _ = run.classify_failure(outcome)

        self.assertEqual(kind, "not_installed")

    def test_a_fast_exit_with_no_tool_call_is_a_quick_exit(self):
        outcome = failed("segfault", seconds=3.0)

        kind, why = run.classify_failure(outcome)

        self.assertEqual(kind, "quick_exit")
        self.assertIn("3s", why)

    def test_a_slow_unexplained_failure_is_other(self):
        outcome = failed("the model wrote something unexpected", seconds=900.0, tool_calls=14)

        kind, _ = run.classify_failure(outcome)

        self.assertEqual(kind, "other")
        self.assertNotIn(kind, run.UNAVAILABLE)

    def test_a_status_code_inside_a_longer_number_is_not_matched(self):
        outcome = failed("request id 14010 failed strangely", seconds=900.0, tool_calls=2)

        kind, _ = run.classify_failure(outcome)

        self.assertEqual(kind, "other")


class WorkAlreadyStartedGuard(unittest.TestCase):
    def test_success_is_done(self):
        outcome = run.read_claude(CLAUDE_OK, "", 0)

        verdict, _ = run.decide(outcome, actions_logged=4, run_closed=True)

        self.assertEqual(verdict, "done")

    def test_engine_that_could_not_start_hands_over(self):
        outcome = run.read_claude(CLAUDE_401, "", 1)

        verdict, why = run.decide(outcome, actions_logged=0, run_closed=False)

        self.assertEqual(verdict, "next")
        self.assertIn("401", why)

    def test_logged_actions_block_a_second_engine_even_on_a_usage_limit(self):
        outcome = failed("Claude AI usage limit reached", tool_calls=0)

        verdict, why = run.decide(outcome, actions_logged=2, run_closed=False)

        self.assertEqual(verdict, "stop")
        self.assertIn("2 action(s)", why)

    def test_a_closed_run_blocks_a_second_engine(self):
        outcome = failed("API Error: 529 overloaded")

        verdict, _ = run.decide(outcome, actions_logged=0, run_closed=True)

        self.assertEqual(verdict, "stop")

    def test_an_unreadable_action_log_blocks_a_second_engine(self):
        outcome = failed("API Error: 401")

        verdict, why = run.decide(outcome, actions_logged=None, run_closed=False)

        self.assertEqual(verdict, "stop")
        self.assertIn("could not be read", why)

    def test_commands_already_run_block_a_second_engine(self):
        outcome = failed("Claude AI usage limit reached", tool_calls=3)

        verdict, why = run.decide(outcome, actions_logged=0, run_closed=False)

        self.assertEqual(verdict, "stop")
        self.assertIn("3 command(s)", why)

    def test_a_timeout_blocks_a_second_engine(self):
        outcome = failed("", timed_out=True, seconds=2700.0, tool_calls=None)

        verdict, _ = run.decide(outcome, actions_logged=0, run_closed=False)

        self.assertEqual(verdict, "stop")

    def test_unexplained_failure_before_any_command_hands_over(self):
        outcome = failed("panic in the CLI", seconds=200.0, tool_calls=0)

        verdict, _ = run.decide(outcome, actions_logged=0, run_closed=False)

        self.assertEqual(verdict, "next")

    def test_unexplained_slow_failure_with_unreadable_output_stops(self):
        outcome = failed("garbage", seconds=200.0, tool_calls=None)

        verdict, why = run.decide(outcome, actions_logged=0, run_closed=False)

        self.assertEqual(verdict, "stop")
        self.assertIn("nobody can tell", why)

    def test_an_answer_without_a_single_command_is_not_a_run(self):
        outcome = run.Outcome(ok=True, returncode=0, tool_calls=0, seconds=4.0,
                              final_text="Claude AI usage limit reached|1795446000")

        settled = run.settle(outcome)
        verdict, _ = run.decide(settled, actions_logged=0, run_closed=False)

        self.assertFalse(settled.ok)
        self.assertEqual(verdict, "next")

    def test_an_answer_after_real_work_stays_a_success(self):
        outcome = run.read_codex(CODEX_OK, "", 0)

        settled = run.settle(outcome)

        self.assertTrue(settled.ok)


class ChooseNextEngine(unittest.TestCase):
    def test_first_ready_engine_wins_and_later_ones_are_never_asked(self):
        asked = []

        def readiness(name):
            asked.append(name)
            return {"claude": ("unavailable", "weekly usage is 87%, at or over the 85% cap"),
                    "codex": ("ready", "signed in")}[name]

        index, skipped = run.choose_engine(["claude", "codex", "kimi", "deepseek"], 0, readiness)

        self.assertEqual(index, 1)
        self.assertEqual(skipped, [("claude", "weekly usage is 87%, at or over the 85% cap")])
        self.assertEqual(asked, ["claude", "codex"])

    def test_an_engine_without_a_credential_is_passed_over_without_a_word(self):
        states = {"claude": ("no credential", ""), "codex": ("no credential", ""), "deepseek": ("ready", "")}

        index, skipped = run.choose_engine(["claude", "codex", "deepseek"], 0, states.get)

        self.assertEqual(index, 2)
        self.assertEqual(skipped, [])

    def test_search_starts_after_the_engine_that_failed(self):
        states = {"claude": ("ready", ""), "codex": ("ready", ""), "kimi": ("ready", "")}

        index, _ = run.choose_engine(["claude", "codex", "kimi"], 1, states.get)

        self.assertEqual(index, 1)

    def test_nothing_ready_answers_none_with_the_reasons(self):
        states = {"claude": ("unavailable", "its token was refused (HTTP 401)"), "kimi": ("no credential", "")}

        index, skipped = run.choose_engine(["claude", "kimi"], 0, states.get)

        self.assertIsNone(index)
        self.assertEqual(skipped, [("claude", "its token was refused (HTTP 401)")])

    def test_chain_is_parsed_in_order_without_repeats(self):
        text = " Claude, codex  claude,,deepseek "

        names = run.parse_chain(text)

        self.assertEqual(names, ["claude", "codex", "deepseek"])


class WeeklyCap(unittest.TestCase):
    def test_reading_comes_from_the_seven_day_window(self):
        outcome = run.read_claude(CLAUDE_OK, "", 0)

        percent, refused = run.weekly_reading(outcome.rate_limit)

        self.assertEqual((percent, refused), (71, False))

    def test_under_the_cap_may_run(self):
        self.assertEqual(run.over_cap(71, False, cap=85), "")

    def test_at_the_cap_may_not_run(self):
        why = run.over_cap(85, False, cap=85)

        self.assertIn("85%", why)

    def test_a_refused_account_may_not_run_whatever_the_percentage(self):
        self.assertTrue(run.over_cap(40, True, cap=85))

    def test_no_reading_does_not_block(self):
        percent, refused = run.weekly_reading(None)

        self.assertEqual(run.over_cap(percent, refused, cap=85), "")


class ReadingEachEngine(unittest.TestCase):
    def test_claude_reports_tool_calls_turns_and_its_own_cost(self):
        outcome = run.read_claude(CLAUDE_OK, "", 0)

        self.assertTrue(outcome.ok)
        self.assertEqual((outcome.tool_calls, outcome.turns, outcome.cost_usd), (1, 3, 0.0614))

    def test_a_cost_claude_code_could_not_price_is_never_reported(self):
        engine = run.engines({})["deepseek"]

        outcome = run.read_outcome(engine, DEEPSEEK_OK, "", 0)

        self.assertTrue(outcome.ok)
        self.assertIsNone(outcome.cost_usd)
        self.assertEqual(outcome.turns, 3)

    def test_codex_reports_steps_and_no_cost(self):
        outcome = run.read_codex(CODEX_OK, "Reading additional input from stdin...", 0)

        self.assertTrue(outcome.ok)
        self.assertEqual((outcome.tool_calls, outcome.turns, outcome.cost_usd), (1, 2, None))
        self.assertEqual(outcome.final_text, "done")

    def test_kimi_reports_steps_and_no_cost(self):
        outcome = run.read_kimi(KIMI_OK, "", 0)

        self.assertTrue(outcome.ok)
        self.assertEqual((outcome.tool_calls, outcome.turns, outcome.cost_usd), (2, 2, None))

    def test_output_that_is_not_json_leaves_tool_calls_unknown(self):
        outcome = run.read_claude("Killed", "", 137)

        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.tool_calls)


class WhatAnEngineIsHanded(unittest.TestCase):
    BASE = {"PATH": "/usr/bin", "HOME": "/state/home", "CLAUDE_CODE_OAUTH_TOKEN": "leftover-claude-token",
            "ANTHROPIC_API_KEY": "leftover-key", "GH_TOKEN": "leftover-gh", "OPENAI_API_KEY": "leftover-openai"}
    GITHUB = {"GH_TOKEN": "gh-token-for-the-run"}

    def test_each_engine_gets_only_its_own_credential(self):
        specs = run.engines({})
        for name, secret in (("claude", {"CLAUDE_CODE_OAUTH_TOKEN": "work-token"}),
                             ("deepseek", {"DEEPSEEK_API_KEY": "deepseek-key"}), ("codex", {}), ("kimi", {})):
            with self.subTest(engine=name):
                env = run.engine_env(specs[name], secret, self.GITHUB, "reduced", 80, base=self.BASE)

                self.assertNotIn("leftover", " ".join(env.values()))
                self.assertNotIn("OPENAI_API_KEY", env)
                self.assertEqual("CLAUDE_CODE_OAUTH_TOKEN" in env, name == "claude")
                self.assertEqual("ANTHROPIC_AUTH_TOKEN" in env, name == "deepseek")

    def test_a_reduced_run_has_no_github_token_and_a_full_run_has_it(self):
        engine = run.engines({})["claude"]

        reduced = run.engine_env(engine, {"CLAUDE_CODE_OAUTH_TOKEN": "t"}, self.GITHUB, "reduced", 80, base=self.BASE)
        full = run.engine_env(engine, {"CLAUDE_CODE_OAUTH_TOKEN": "t"}, self.GITHUB, "full", 150, base=self.BASE)

        self.assertNotIn("GH_TOKEN", reduced)
        self.assertEqual(full["GH_TOKEN"], "gh-token-for-the-run")

    def test_deepseek_is_claude_code_pointed_at_deepseek_and_nowhere_else(self):
        engine = run.engines({})["deepseek"]

        env = run.engine_env(engine, {"DEEPSEEK_API_KEY": "deepseek-key"}, {}, "reduced", 80, base=self.BASE)

        self.assertEqual(env["ANTHROPIC_BASE_URL"], "https://api.deepseek.com/anthropic")
        self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "deepseek-key")
        self.assertNotIn("DEEPSEEK_API_KEY", env)

    def test_claude_command_carries_the_step_cap_and_the_budget(self):
        engine = run.engines({})["claude"]

        command = run.engine_command(engine, "PROMPT", 150, 4.5)

        self.assertEqual(command[command.index("--max-turns") + 1], "150")
        self.assertEqual(command[command.index("--max-budget-usd") + 1], "4.50")
        self.assertEqual(command[command.index("--permission-mode") + 1], "bypassPermissions")

    def test_no_budget_means_no_budget_flag(self):
        engine = run.engines({})["claude"]

        command = run.engine_command(engine, "PROMPT", 150, None)

        self.assertNotIn("--max-budget-usd", command)

    def test_kimi_step_cap_travels_in_its_environment(self):
        engine = run.engines({})["kimi"]

        env = run.engine_env(engine, {}, {}, "reduced", 80, base=self.BASE)
        command = run.engine_command(engine, "PROMPT", 80)

        self.assertEqual(env["KIMI_LOOP_MAX_STEPS_PER_TURN"], "80")
        self.assertEqual(command[:3], ["kimi", "-p", "PROMPT"])

    def test_codex_prompt_is_the_last_argument_after_a_separator(self):
        engine = run.engines({})["codex"]

        command = run.engine_command(engine, "--looks-like-a-flag", 80, work="/work")

        self.assertEqual(command[-2:], ["--", "--looks-like-a-flag"])
        self.assertIn("--ignore-user-config", command)

    def test_only_listed_engines_get_the_full_run(self):
        self.assertEqual(run.mode_for("claude", "claude"), "full")
        self.assertEqual(run.mode_for("codex", "claude"), "reduced")
        self.assertEqual(run.mode_for("codex", "claude, codex"), "full")

    def test_reduced_limits_are_never_looser_than_full_ones(self):
        full, reduced = run.limits_for("full"), run.limits_for("reduced")

        self.assertTrue(all(reduced[key] <= full[key] for key in full))
        self.assertEqual((reduced["fills"], reduced["inbox"]), (0, 0))

    def test_prompt_fills_in_for_both_kinds_of_run(self):
        specs = run.engines({})
        line = run.engine_line(specs["codex"], "reduced", [("claude", "weekly usage is 87%, at or over the 85% cap")])

        full = run.build_prompt(specs["claude"], "full", 7, self.GITHUB, "", 5.0)
        reduced = run.build_prompt(specs["codex"], "reduced", 7, self.GITHUB, line, None)

        self.assertIn("run id 7", full)
        self.assertIn("GitHub as the owner", full)
        self.assertNotIn("fallback run", full)
        self.assertIn("about $5 of model spend", full)
        self.assertIn("Codex CLI", reduced)
        self.assertIn("audit and propose only", reduced)
        self.assertIn("No GitHub write access", reduced)
        self.assertIn(line, reduced)
        self.assertNotIn("{", reduced.replace('{"', "").replace("{...}", ""))


class BudgetAndWording(unittest.TestCase):
    def test_a_run_never_gets_more_than_is_left_this_week(self):
        budget = {"weekly_usd": 30, "per_run_usd": 5, "remaining_usd": 1.25}

        self.assertEqual(run.run_budget(budget), 1.25)

    def test_the_override_replaces_the_sites_per_run_figure(self):
        budget = {"weekly_usd": 30, "per_run_usd": 5, "remaining_usd": 26.13}

        self.assertEqual(run.run_budget(budget, override=2.0), 2.0)

    def test_no_budget_anywhere_means_no_cap(self):
        self.assertIsNone(run.run_budget(None))
        self.assertIsNone(run.run_budget({"weekly_usd": None, "per_run_usd": None, "remaining_usd": None}))

    def test_limits_text_names_the_budget(self):
        text = run.limits_text({"weekly_usd": 30, "per_run_usd": 5, "remaining_usd": 26.13})

        self.assertIn("Weekly budget $30, $5 a run.", text)

    def test_keys_and_tokens_are_taken_out_of_text(self):
        text = "failed with sk-ant-oat01-AbCdEfGhIjKlMnOp and my-very-own-secret and ghp_abcdefghijklmnopqrstuvwx"

        cleaned = run.redact(text, ["my-very-own-secret"])

        self.assertEqual(cleaned, "failed with [removed] and [removed] and [removed]")

    def test_an_ordinary_run_has_no_engine_line(self):
        engine = run.engines({})["claude"]

        self.assertEqual(run.engine_line(engine, "full", []), "")

    def test_a_fallback_run_says_which_engine_and_why(self):
        engine = run.engines({})["codex"]

        line = run.engine_line(engine, "reduced", [("claude", "weekly usage is 87%, at or over the 85% cap")])

        self.assertIn("Codex CLI", line)
        self.assertIn("audit and propose only", line)
        self.assertIn("claude was skipped: weekly usage is 87%", line)

    def test_chain_text_lists_ready_engines_in_order_and_names_the_missing(self):
        specs = run.engines({})

        text = run.chain_text(["claude", "codex", "kimi"], specs, lambda name: name != "kimi")

        self.assertLess(text.index("Claude Code"), text.index("Codex CLI"))
        self.assertIn("Not set up: kimi.", text)


if __name__ == "__main__":
    unittest.main()
