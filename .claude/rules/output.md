---
paths:
  - "logdetective/output/**"
---

# Output

- Log text is hostile. In HTML it goes through JSON and `textContent`, never `innerHTML`. In the terminal it
  goes through `clean()`.
- The report is one file that works offline: no links to scripts, fonts or images elsewhere.
- The case file stays under 200 lines, is always masked, and is meant to be shared.
- A service name, file name or command can hold a secret too. Mask it like a message.
- Never overwrite a log or a file logdetective did not write; `check_output` guards this.
- Say what was assumed, such as a missing time zone, and what could not be read.
