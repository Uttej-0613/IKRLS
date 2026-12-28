import React, { useEffect, useState } from "react";

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    credentials: "include",
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

export default function NotificationSettings() {
  const [prefs, setPrefs] = useState(null);
  const [subs, setSubs] = useState([]);
  const [history, setHistory] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const permission = typeof Notification !== "undefined" ? Notification.permission : "unsupported";

  const loadAll = async () => {
    setLoading(true);
    setError("");
    try {
      const [p, s, h] = await Promise.all([
        apiJson("/api/notifications/preferences"),
        apiJson("/api/notifications/push/subscriptions"),
        apiJson("/api/notifications/history?limit=10"),
      ]);
      setPrefs(p);
      setSubs(s.subscriptions || []);
      setHistory(h.cycles || []);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    loadAll();
  }, []);

  const savePrefs = async (patch) => {
    setError("");
    setNotice("");
    try {
      const updated = await apiJson("/api/notifications/preferences", {
        method: "PUT",
        body: JSON.stringify(patch),
      });
      setPrefs(updated);
      setNotice("Notification preferences saved.");
    } catch (e) {
      setError(e.message);
    }
  };

  const removeSub = async (id) => {
    setError("");
    try {
      await apiJson(`/api/notifications/push/subscriptions/${id}`, { method: "DELETE" });
      await loadAll();
    } catch (e) {
      setError(e.message);
    }
  };

  if (loading) return <p style={{ opacity: 0.75 }}>Loading notification settings...</p>;
  if (!prefs) return error ? <div style={{ color: "#ef4444" }}>{error}</div> : null;

  return (
    <div style={{ display: "grid", gap: 16, maxWidth: 540 }}>
      <h3 style={{ margin: 0 }}>Automated Reminder Settings</h3>
      {error && <div style={{ color: "#ef4444" }}>{error}</div>}
      {notice && <div style={{ color: "#10b981" }}>{notice}</div>}

      <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input
          type="checkbox"
          checked={prefs.enabled}
          onChange={(e) => setPrefs({ ...prefs, enabled: e.target.checked })}
        />
        Enable automated study reminders
      </label>

      <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input
          type="checkbox"
          checked={prefs.email_enabled}
          onChange={(e) => setPrefs({ ...prefs, email_enabled: e.target.checked })}
        />
        Email reminders
      </label>

      <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input
          type="checkbox"
          checked={prefs.push_enabled}
          disabled={permission === "denied"}
          onChange={(e) => setPrefs({ ...prefs, push_enabled: e.target.checked })}
        />
        Browser push reminders {permission === "denied" ? "(Blocked by browser)" : `(${permission})`}
      </label>

      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
        <label>
          Frequency (hours)
          <input
            type="number"
            min={1}
            max={168}
            style={{ width: "100%" }}
            value={prefs.frequency_hours}
            onChange={(e) => setPrefs({ ...prefs, frequency_hours: Number(e.target.value) })}
          />
        </label>
        <label>
          Timezone
          <input
            style={{ width: "100%" }}
            value={prefs.timezone}
            onChange={(e) => setPrefs({ ...prefs, timezone: e.target.value })}
          />
        </label>
        <label>
          Quiet Start (HH:MM)
          <input
            placeholder="22:00"
            style={{ width: "100%" }}
            value={prefs.quiet_hours_start || ""}
            onChange={(e) => setPrefs({ ...prefs, quiet_hours_start: e.target.value })}
          />
        </label>
        <label>
          Quiet End (HH:MM)
          <input
            placeholder="07:00"
            style={{ width: "100%" }}
            value={prefs.quiet_hours_end || ""}
            onChange={(e) => setPrefs({ ...prefs, quiet_hours_end: e.target.value })}
          />
        </label>
      </div>

      <button
        type="button"
        onClick={() =>
          savePrefs({
            enabled: prefs.enabled,
            email_enabled: prefs.email_enabled,
            push_enabled: prefs.push_enabled,
            frequency_hours: prefs.frequency_hours,
            timezone: prefs.timezone,
            quiet_hours_start: prefs.quiet_hours_start || "",
            quiet_hours_end: prefs.quiet_hours_end || "",
          })
        }
      >
        Save Preferences
      </button>

      <div style={{ fontSize: 13, opacity: 0.8 }}>
        <div>Last reminded: {prefs.last_reminded_at || "Never"}</div>
        <div>Next eligible: {prefs.next_eligible_at || "When pending topics exist"}</div>
      </div>

      <section>
        <h4>Active Push Subscriptions ({subs.length})</h4>
        {subs.length === 0 ? (
          <p style={{ opacity: 0.7, fontSize: 13 }}>No push subscriptions registered.</p>
        ) : (
          <ul style={{ paddingLeft: 18 }}>
            {subs.map((s) => (
              <li key={s.id}>
                <code>{s.endpoint.slice(0, 48)}...</code>{" "}
                <button type="button" onClick={() => removeSub(s.id)}>Remove</button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section>
        <h4>Recent Reminder Cycles</h4>
        {history.length === 0 ? (
          <p style={{ opacity: 0.7, fontSize: 13 }}>No reminder cycles recorded yet.</p>
        ) : (
          <ul style={{ paddingLeft: 18 }}>
            {history.map((c) => (
              <li key={c.id}>
                <code>{c.status}</code> — {c.pending_count} pending topic(s) ({c.created_at})
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
