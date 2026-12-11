---
# auto-generated for the canvas-impact-analysis plugin
description: Produce a Canvas impact assessment for a pull request — does it hold up on SaaS, self-hosted/OHE VM, and standalone Canvas — and post a verdict-first matrix comment. Read-only.
---

Read and follow the complete instructions in the SKILL.md file located in this skill's directory.

The target PR is: $ARGUMENTS

If no PR was given, ask for the repository and PR number before starting. This
skill grades the Canvas UI and the self-hosted/OHE VM experience specifically;
for deployment-surface or chart-level impact with no Canvas-visible change,
point the requester at the private `ohe-impact-analysis` / `saas-impact-analysis`
skills instead.
