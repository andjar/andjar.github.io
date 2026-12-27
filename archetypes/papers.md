---
title: "{{ replace .Name "-" " " | title }}"
date: {{ .Date }}
draft: true

# Paper metadata
coauthors:
{{- range .Params.coauthors }}
  - "{{ . }}"
{{- end }}

journal: "Journal of Scholarly Things"
publication_type: "Article"
doi: "10.1234/journal.12345"
nva_id: ""
youtube: ""

# Standard hugo params
summary: "A brief summary of the paper for the list page."
tags: []
---

This is the main description of your paper. You can write a few paragraphs here explaining the work, its significance, and your contribution. You can use **Markdown** freely.