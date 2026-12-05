---
title: CodeGuardian AI
emoji: 🛡️
colorFrom: yellow
colorTo: green
sdk: docker
app_port: 7860
pinned: false
short_description: Finds and fixes the bug behind failing Python tests, with proof
---

# CodeGuardian AI

An autonomous Python debugging agent (LangGraph). Give it a public GitHub repo with failing pytest tests, or run
one of the samples: it lists the bugs with file and line, fixes the ones you pick in a sandbox copy, and proves
each fix (full test suite, side effects, a new regression test, mutation testing) before you approve it.

Team Loop De Loop (Newton School of Technology, Agentic AI). Source: https://github.com/bhavesh-210/CodeGuardian_Ai

The app asks for an access code: it runs code from the repos you give it, so it is not open to everyone.
