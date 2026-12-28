# Scope your project

Tell your agent what the circuit should do and how you’ll know it works.

## 1. Start with one job

For a garage door monitor, start with detecting whether the door is open. You can test that with a magnetic switch and an LED, independent of the opener.

## 2. Give your agent the constraints

List the parts you have, the power source and anything the circuit must never do. Try this prompt:

```text
I have a 5 V supply, a reed switch and a red LED. I want the LED to light when the garage door is open. Keep the circuit separate from the opener. Ask me what you need to know before you draw the schematic.
```

## 3. Decide what to test

Ask your agent to check both switch positions. Which one turns the LED on? What happens if the switch wire breaks?

## Next

- [Create your first circuit](/docs/first-circuit/)
- [Use practical prompts](/docs/prompts/)
