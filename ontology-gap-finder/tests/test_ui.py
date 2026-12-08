from app.ui import chat_prompt, chat_reply, results_table
from app.schemas import RunResult
from tests.conftest import VALID_SQL, make_gap, make_gen, make_val


def test_chat_messages_show_status_sql_and_gaps():
    gap = RunResult(prompt_id=3, prompt_text="p", final_status="GAP",
                    generation=make_gen("no", None, ["x"]), validation=make_val("NOT_GENERATED", [make_gap()]))
    msg = chat_reply(gap)
    assert msg["role"] == "assistant"
    assert "status-gap" in msg["content"] and "SQL not generated" in msg["content"]
    assert "OUT_OF_DOMAIN" in msg["content"] and "```yaml" in msg["content"]

    ok = RunResult(prompt_id=1, prompt_text="p", final_status="SUCCESS", syntax_ok=True,
                   generation=make_gen("yes", VALID_SQL), validation=make_val("VALID"))
    assert "```sql" in chat_reply(ok)["content"]
    assert chat_prompt("custom", "hi")["content"].startswith("**Custom prompt**")
    assert len(results_table([gap, ok]).data) == 2
