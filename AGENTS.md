## Coding Principles

- **Safe from bugs.** Code must behave correctly now (correctness) and keep behaving correctly as it changes (defensiveness).
- **Easy to understand.** Write for the next person who has to fix or extend this code. That person is often you in six months, and you will have forgotten the details.
- **Ready for change.** Software always changes. Prefer designs that can be modified in place over designs that force a rewrite.
- **Minimal.** Write the least code that solves the problem. Do not add features, options, or abstractions that are not needed yet.
- **Modular.** Use functions, classes, and clear abstractions so each piece has one job and can be changed independently.

## Style

### Readability
- Favor simple, explicit code over clever shorthand.
- Keep one idea per line. Do not pack multiple operations into a single expression.
- Use descriptive names so the code explains itself.

### Function Docstrings
Give every new function a short docstring with three parts: a one-line overview, its parameters, and its return value.

    def normalize_scores(scores, max_score):
        """
        Scale raw scores to the range 0 to 1.

        Params:
            scores: List of raw numeric scores.
            max_score: Highest possible raw score, must be greater than 0.

        Returns:
            List of scores divided by max_score.
        """

### Comments
- Add comments only when the code cannot explain itself, such as for a non-obvious reason or constraint.
- Explain why, not what. Do not narrate every change.
- Keep comments short and high level.
- Do not use em dashes in comments.

### Section Headers
- Mark sections with a plain title comment, such as `# Data loading`.
- Do not use long divider lines such as `# =====`.