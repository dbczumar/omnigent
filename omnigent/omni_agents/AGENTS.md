# Writing agent prompts, tool descriptions and skills
Everything here is loaded into a model's context, often on every turn. Treat it like hot-path code.

## Where a behavior fix goes
Fix it in the first place that works:
1. **Code:** validation, defaults or refusals in the server or tool. A model can't skip code.
2. **The tool's description:** rules for every use of that tool.
3. **The system skill for that kind of work:** the how-to, loaded when relevant.
4. **The always-loaded guidance:** only *when* to do something (naming the skill to load), and hard rules that must never be skipped.
A fix that adds to (4) removes as much from it elsewhere.

## Budgets
- Always-loaded guidance: 6,000 characters or less in total. `test_always_loaded_guidance_fits_budget` in `tests/omni_agents/test_guidance_budget.py`, which lands with the guidance split into skills, fails past that.
- An agent's default mandate: about 1,500 tokens.
- Keep sections small, under `###` headings, so a live update ships just the changed section (under 9,000 characters).
- Skill descriptions: one line each. They count against the startup budget.

## How to edit
- Change the rule that's wrong. Don't add one that patches around it. Never rewrite a whole prompt at once.
- Fold repeats into one rule. Delete rules that code now enforces.
- Say it once, in the most specific place.
- Use plain words. No ticket numbers, ids or incident history in prompt text: reasons go in the PR.

## Proving a change
- Add an end-to-end test that drives a real model through the real server for the case fixed, plus one nearby case that must not change.
- After deploy, check that a running chat follows it on its next turn.
- Post the before and after size of the always-loaded text in the PR.

## Agents updating themselves
The same rules apply to what an agent writes about itself:
- standing rules in its mandate;
- procedures in skills;
- facts in memory;
- one person's style in their preferences.
Fix the part that caused a miss instead of adding a rule on top, and stay within the budgets. Once agents get a self-update system skill that teaches this at runtime, keep it in step with this file.
