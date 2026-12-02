// Connecting the Director to an AI: pick a service, paste a key, pick a model. Opened from Settings and Director.
// The key is sent once; the station keeps it and never sends it back (see station/director/connection.py).
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { api, type AiProvider, type AiState } from "../api";
import { useStation } from "../station";
import { Drawer, Field, Segmented } from "../ui";

const PROVIDERS: { value: AiProvider; label: string }[] = [
  { value: "claude", label: "Claude" }, { value: "openai", label: "OpenAI" }, { value: "other", label: "Other" },
];
const KEYS = {
  claude: { label: "Claude API key", placeholder: "sk-ant-…", url: "https://platform.claude.com/settings/keys", site: "the Claude Console", plan: "A Claude Pro or Max plan doesn't include it." },
  openai: { label: "OpenAI API key", placeholder: "sk-…", url: "https://platform.openai.com/api-keys", site: "OpenAI's platform site", plan: "A ChatGPT plan doesn't include it." },
};

export function useAi(): [AiState | null, (s: AiState) => void] {
  const [state, setState] = useState<AiState | null>(null);
  const load = useCallback(() => { api.ai().then(setState, () => undefined); }, []);
  useEffect(load, [load]);
  return [state, setState];
}

export const modelName = (s: AiState) => s.models[s.provider].find((m) => m.id === s.model)?.name ?? s.model;

export function AiDrawer({ state, onSaved, onClose }: { state: AiState; onSaved: (s: AiState) => void; onClose: () => void }) {
  const { act } = useStation();
  // A local Claude-compatible server from station.toml isn't one of the choices here; start from plain Claude.
  const current = state.connected && !(state.provider === "claude" && state.base_url) ? state : null;
  const firstModel = (p: AiProvider) => (current?.provider === p ? current.model : state.models[p][0]?.id ?? "");
  const [provider, setProvider] = useState<AiProvider>(state.provider);
  const [model, setModel] = useState(firstModel(state.provider));
  const [url, setUrl] = useState(state.provider === "other" ? state.base_url ?? "" : "");
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);

  const pick = (p: AiProvider) => {
    setProvider(p);
    setModel(firstModel(p));
    setKey("");
    setUrl(p === "other" && current?.provider === "other" ? current.base_url ?? "" : "");
  };
  // The station can reuse the key it has only for the same service at the same address.
  const same = current?.provider === provider && (provider !== "other" || url.trim() === current.base_url);
  const hasKey = same && current!.has_key;
  const known = state.models[provider];
  const options = known.some((m) => m.id === model) || !model ? known : [...known, { id: model, name: model, note: "current" }];
  const note = options.find((m) => m.id === model)?.note;
  const changed = !same || !!key.trim() || model.trim() !== current!.model;
  const ready = !!model.trim() && (provider === "other" ? !!url.trim() : hasKey || !!key.trim());

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy || !ready || !changed) return;
    setBusy(true);
    const s = await act("AI", () => api.connectAi({
      provider, model: model.trim(), ...(key.trim() ? { api_key: key.trim() } : {}), ...(provider === "other" ? { base_url: url.trim() } : {}),
    }), (x) => `connected to ${modelName(x)}`);
    setBusy(false);
    if (s) onSaved(s);
  };
  const disconnect = async () => {
    if (!confirm("Forget this AI and its key? The station keeps broadcasting on its rules and blocks.")) return;
    const s = await act("AI", api.disconnectAi, (x) => (x.connected ? `back to ${modelName(x)} from the station's own setup` : "disconnected"));
    if (s) onSaved(s);
  };

  return (
    <Drawer title="Connect an AI" onClose={onClose}
            footer={<button type="submit" form="ai-form" className="primary" disabled={busy || !ready || !changed}>
              {busy ? "Checking…" : same ? "Save" : "Connect"}</button>}>
      <form id="ai-form" onSubmit={submit}>
        <div className="field">
          <span className="label">Service</span>
          <div><Segmented label="AI service" value={provider} options={PROVIDERS} onChange={pick} /></div>
          {provider === "other" && <span className="hint">Any OpenAI-compatible service, such as Google Gemini or OpenRouter, or a model on your own computer with Ollama.</span>}
        </div>

        {provider === "other" && (
          <Field label="Address" hint={<>Gemini: https://generativelanguage.googleapis.com/v1beta/openai<br />OpenRouter: https://openrouter.ai/api/v1<br />Ollama: http://that-computer:11434/v1</>}>
            <input value={url} required placeholder="http://192.168.1.20:11434/v1" inputMode="url" autoCapitalize="off" autoCorrect="off" spellCheck={false}
                   onChange={(e) => setUrl(e.target.value)} />
          </Field>
        )}

        {provider === "other" ? (
          <Field label="API key" hint={hasKey ? "A key is saved. Leave this empty to keep it." : "Leave this empty if the service doesn't need one, like Ollama."}>
            <input type="password" value={key} autoComplete="off" onChange={(e) => setKey(e.target.value)} />
          </Field>
        ) : (
          <div className="field">
            <label className="label" htmlFor="ai-key">{KEYS[provider].label}</label>
            <input id="ai-key" type="password" value={key} autoComplete="off" required={!hasKey}
                   placeholder={hasKey ? "Saved. Paste a new one to replace it" : KEYS[provider].placeholder} onChange={(e) => setKey(e.target.value)} />
            <span className="hint">
              Create one at <a href={KEYS[provider].url} target="_blank" rel="noreferrer">{KEYS[provider].site}</a> and paste it here.
              It's billed there for what you use. {KEYS[provider].plan}
            </span>
          </div>
        )}

        {provider === "other" ? (
          <Field label="Model" hint="The model's exact name at that service. It has to support tools (function calling). Connecting sends one tiny test request.">
            <input value={model} required placeholder="qwen3:8b" autoCapitalize="off" autoCorrect="off" spellCheck={false} onChange={(e) => setModel(e.target.value)} />
          </Field>
        ) : (
          <Field label="Model" hint={note ? `${note[0].toUpperCase()}${note.slice(1)}.` : undefined}>
            <select value={model} onChange={(e) => setModel(e.target.value)}>
              {options.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
            </select>
          </Field>
        )}
        <p className="dim small">The key is stored on the station and never shown again. Anyone who can open this dashboard can use the Director with it.</p>
      </form>
      {state.source === "dashboard" && <div className="controls"><button type="button" className="danger" onClick={disconnect}>Disconnect</button></div>}
    </Drawer>
  );
}
