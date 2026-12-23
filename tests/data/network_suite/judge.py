from tracecad.esp32.suite import Check


def judge(scenario_id, run):
    found = any(row.get("kind") == "uart" and row.get("class") == "greeting" for row in run.rows)
    return [Check("greeted", "pass" if found else "fail", "Greeting observed." if found else "No greeting.")]
