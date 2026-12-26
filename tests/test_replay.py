from scripts.replay_surplus import read_history, reconstruct


def test_history_order_resets_and_gaps(tmp_path):
    path = tmp_path / "history.csv"
    path.write_text("""entity_id,state,last_changed
grid,600,2026-12-20T11:00:02+01:00
mode,1,2026-12-20T10:00:00Z
charge,800,2026-12-20T10:00:00Z
discharge,0,2026-12-20T10:00:00Z
input,200,2026-12-20T10:00:01Z
output,0,2026-12-20T10:00:01Z
counter,100,2026-12-20T10:00:03Z
counter,0,2026-12-20T10:00:04Z
input,unavailable,2026-12-20T10:00:05Z
grid,500,2026-12-20T10:00:06Z
input,200,2026-12-20T10:00:07Z
grid,500,2026-12-20T10:01:06Z
""")
    aliases = {key: key for key in ("grid", "mode", "charge", "discharge", "input", "output", "counter")}
    samples, resets = reconstruct(read_history([path], aliases), 12)
    assert [row[1:] for row in samples] == [(800, 800), (None, None), (None, None)]
    assert resets == 1
