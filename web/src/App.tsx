import { FormEvent, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  ChefHat,
  Clock3,
  LoaderCircle,
  LogOut,
  MapPin,
  Minus,
  Package,
  Plus,
  PlusCircle,
  Send,
  ShieldCheck,
  ShoppingBag,
  Sparkles,
  Trash2,
  UserCircle2,
  Utensils,
  XCircle,
} from "lucide-react";
import { API, apiFetch, extractErrorMessage, parseSSEChunks } from "./api";
import { MarkdownMessage } from "./MarkdownMessage";

const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"];
const DIETS = [
  { id: "veg", label: "Vegetarian" },
  { id: "jain", label: "Jain" },
  { id: "eggetarian", label: "Eggetarian" },
  { id: "nonveg", label: "Non-veg" },
];
const ALLERGENS = ["peanut", "dairy", "egg", "gluten", "shellfish", "soy", "tree_nut"];
const STAGES = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];

type CartItem = {
  dish_id: string;
  name: string;
  restaurant_id: string;
  restaurant: string;
  quantity: number;
  unit_price: number;
  subtotal: number;
  veg_type?: string;
  spice_level?: number;
  eligible?: boolean;
  ineligible_reasons?: string[];
};

type TraceItem = {
  name: string;
  args?: Record<string, unknown>;
  status: "running" | "completed" | "failed";
  summary?: string;
};

type ChatMessage = {
  role: "user" | "assistant";
  text: string;
  streaming?: boolean;
};

const QUICK_PROMPTS = [
  "Order something spicy under ₹300 that arrives in 30 minutes.",
  "Show me top-rated restaurants near me.",
  "What's in my cart right now?",
  "Preview my order so I can confirm.",
];

export default function App() {
  const [token, setToken] = useState(localStorage.getItem("twiggy_token") || "");
  const [profile, setProfile] = useState<any>(null);
  const [tab, setTab] = useState<"chat" | "cart" | "orders" | "profile">("chat");

  // Auth state
  const [authMode, setAuthMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [city, setCity] = useState("Bengaluru");
  const [diet, setDiet] = useState("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [budget, setBudget] = useState(500);
  const [authError, setAuthError] = useState("");
  const [busy, setBusy] = useState(false);

  // Chat state
  const [messages, setMessages] = useState<ChatMessage[]>([
    {
      role: "assistant",
      text: "Hey! I’m Genie. Tell me what you’re craving — I’ll check your diet, allergens, budget, and delivery ETA before anything enters your cart.",
    },
  ]);
  const [input, setInput] = useState("");
  const [conversationId, setConversationId] = useState<string | undefined>();
  const [conversations, setConversations] = useState<any[]>([]);
  const [trace, setTrace] = useState<TraceItem[]>([]);
  const [statusPhase, setStatusPhase] = useState("");
  const [bannerError, setBannerError] = useState("");
  const [bannerInfo, setBannerInfo] = useState("");

  // Cart / preview / orders / preferences
  const [cart, setCart] = useState<any>({ items: [], total: 0, item_count: 0, safety_issues: [] });
  const [preview, setPreview] = useState<any>(null);
  const [highValueAck, setHighValueAck] = useState(false);
  const [orders, setOrders] = useState<any[]>([]);
  const [prefs, setPrefs] = useState<any>(null);
  const [trackingOrderId, setTrackingOrderId] = useState<number | null>(null);
  const trackingAbortRef = useRef<AbortController | null>(null);
  const chatEndRef = useRef<HTMLDivElement | null>(null);

  // Profile form state
  const [pName, setPName] = useState("");
  const [pCity, setPCity] = useState("Bengaluru");
  const [pDiet, setPDiet] = useState("veg");
  const [pAllergens, setPAllergens] = useState<string[]>([]);
  const [pBudget, setPBudget] = useState(500);
  const [pAddrLabel, setPAddrLabel] = useState("");
  const [pLat, setPLat] = useState("");
  const [pLng, setPLng] = useState("");
  const [profileSaving, setProfileSaving] = useState(false);

  const toggleInList = (list: string[], val: string) =>
    list.includes(val) ? list.filter((x) => x !== val) : [...list, val];

  const signOut = () => {
    trackingAbortRef.current?.abort();
    localStorage.removeItem("twiggy_token");
    setToken("");
    setProfile(null);
    setCart({ items: [], total: 0, item_count: 0, safety_issues: [] });
    setPreview(null);
    setOrders([]);
    setConversations([]);
    setConversationId(undefined);
    setTrace([]);
    setAuthError("");
    setBannerError("");
    setBannerInfo("");
  };

  const refreshAll = async (tok = token) => {
    if (!tok) return;
    try {
      const [p, c, o, convs, pf] = await Promise.all([
        apiFetch("/api/profile", { token: tok }),
        apiFetch("/api/cart", { token: tok }),
        apiFetch("/api/orders", { token: tok }),
        apiFetch("/api/genie/conversations", { token: tok }),
        apiFetch("/api/genie/preferences", { token: tok }),
      ]);
      setProfile(p);
      setCart(c);
      setOrders(o);
      setConversations(convs);
      setPrefs(pf);
      setPName(p.name || "");
      setPCity(p.city || "Bengaluru");
      setPDiet(p.diet || "veg");
      setPAllergens(p.allergens || []);
      setPBudget(p.budget || 500);
      setPAddrLabel(p.address?.label || "");
      setPLat(p.address?.lat !== undefined ? String(p.address.lat) : "");
      setPLng(p.address?.lng !== undefined ? String(p.address.lng) : "");
    } catch (err: any) {
      const msg = extractErrorMessage(err);
      if (msg.toLowerCase().includes("token") || msg.toLowerCase().includes("unknown user") || msg.includes("401")) {
        signOut();
      } else {
        setBannerError(msg);
      }
    }
  };

  useEffect(() => {
    if (token) refreshAll(token);
    return () => trackingAbortRef.current?.abort();
  }, [token]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, statusPhase]);

  const handleAuth = async (e: FormEvent) => {
    e.preventDefault();
    setAuthError("");
    if (!email.trim() || !email.includes("@")) {
      setAuthError("Please enter a valid email address (for example, name@example.com).");
      return;
    }
    if (authMode === "signup" && password.length < 8) {
      setAuthError("Password must be at least 8 characters long.");
      return;
    }
    if (!password) {
      setAuthError("Please enter your password.");
      return;
    }
    setBusy(true);
    try {
      const endpoint = authMode === "login" ? "/api/auth/login" : "/api/auth/signup";
      const payload =
        authMode === "login"
          ? { email: email.trim(), password }
          : {
              email: email.trim(),
              password,
              name: name.trim() || "Twiggy User",
              city,
              diet,
              allergens,
              budget: Number(budget) || 500,
            };
      const d = await apiFetch<{ token: string; user: any }>(endpoint, {
        method: "POST",
        body: payload,
      });
      localStorage.setItem("twiggy_token", d.token);
      setToken(d.token);
      setProfile(d.user);
      setTab("chat");
    } catch (err) {
      setAuthError(extractErrorMessage(err, "Authentication failed."));
    } finally {
      setBusy(false);
    }
  };

  const startNewChat = () => {
    setConversationId(undefined);
    setTrace([]);
    setPreview(null);
    setHighValueAck(false);
    setBannerError("");
    setMessages([
      {
        role: "assistant",
        text: "Fresh chat started! Tell me what you’d like to order — I’ll keep your dietary profile and budget in mind.",
      },
    ]);
  };

  const loadConversation = async (id: string) => {
    setBannerError("");
    try {
      const conv = await apiFetch(`/api/genie/conversations/${id}`, { token });
      setConversationId(conv.id);
      setMessages(
        (conv.messages || []).map((m: any) => ({ role: m.role, text: m.content || m.text || "" }))
      );
      setTrace(conv.last_tool_trace || []);
      setTab("chat");
    } catch (err) {
      setBannerError(extractErrorMessage(err));
    }
  };

  const sendMessage = async (overrideText?: string) => {
    const text = (overrideText ?? input).trim();
    if (!text || busy) return;
    setInput("");
    setBannerError("");
    setBannerInfo("");
    setTrace([]);
    setStatusPhase("Thinking…");
    setMessages((m) => [...m, { role: "user", text }, { role: "assistant", text: "", streaming: true }]);
    setBusy(true);

    try {
      const res = await fetch(API + "/api/genie/chat", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
        },
        body: JSON.stringify({ message: text, conversation_id: conversationId }),
      });

      if (!res.ok) {
        let errBody: any = null;
        try {
          errBody = await res.json();
        } catch {
          errBody = null;
        }
        throw new Error(extractErrorMessage(errBody, `Chat failed (${res.status})`));
      }

      const reader = res.body!.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      let streamedText = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const { events, rest } = parseSSEChunks(buf);
        buf = rest;

        for (const ev of events) {
          if (ev.event === "status") {
            setStatusPhase(ev.data?.phase === "thinking" ? "Genie is thinking…" : "Checking…");
          } else if (ev.event === "tool_start") {
            setStatusPhase(`Calling ${String(ev.data?.name || "tool").replaceAll("_", " ")}…`);
            setTrace((t) => [
              ...t,
              { name: ev.data.name, args: ev.data.args, status: "running", summary: "Running…" },
            ]);
          } else if (ev.event === "tool_result") {
            setTrace((t) => {
              const copy = [...t];
              const idx = copy.map((x) => x.name).lastIndexOf(ev.data.name);
              const entry: TraceItem = {
                name: ev.data.name,
                args: ev.data.args,
                status: ev.data.status === "failed" ? "failed" : "completed",
                summary: ev.data.summary,
              };
              if (idx >= 0 && copy[idx].status === "running") copy[idx] = entry;
              else copy.push(entry);
              return copy;
            });
          } else if (ev.event === "preview") {
            setPreview(ev.data);
            setHighValueAck(false);
          } else if (ev.event === "delta") {
            const piece = ev.data?.text || "";
            streamedText += piece;
            setMessages((m) => {
              const copy = [...m];
              const last = copy[copy.length - 1];
              if (last && last.role === "assistant") {
                copy[copy.length - 1] = { ...last, text: streamedText, streaming: true };
              }
              return copy;
            });
          } else if (ev.event === "message") {
            if (ev.data?.conversation_id) setConversationId(ev.data.conversation_id);
            const finalText = ev.data?.text || streamedText;
            setMessages((m) => {
              const copy = [...m];
              const last = copy[copy.length - 1];
              if (last && last.role === "assistant") {
                copy[copy.length - 1] = { role: "assistant", text: finalText, streaming: false };
              }
              return copy;
            });
          } else if (ev.event === "error") {
            throw new Error(extractErrorMessage(ev.data, "Genie encountered an error."));
          }
        }
      }

      await refreshAll();
    } catch (err) {
      const msg = extractErrorMessage(err);
      setMessages((m) => {
        const copy = [...m];
        const last = copy[copy.length - 1];
        if (last && last.role === "assistant" && !last.text) {
          copy[copy.length - 1] = { role: "assistant", text: `I hit a snag: ${msg}`, streaming: false };
        } else {
          copy.push({ role: "assistant", text: `I hit a snag: ${msg}`, streaming: false });
        }
        return copy;
      });
    } finally {
      setBusy(false);
      setStatusPhase("");
    }
  };

  const updateQty = async (dishId: string, qty: number) => {
    setBannerError("");
    try {
      const updated = await apiFetch(`/api/cart/items/${dishId}`, {
        method: "PATCH",
        token,
        body: { quantity: Math.max(0, qty) },
      });
      setCart(updated);
      setPreview(null);
      setHighValueAck(false);
    } catch (err) {
      setBannerError(extractErrorMessage(err));
    }
  };

  const clearCart = async () => {
    setBannerError("");
    try {
      await apiFetch("/api/cart", { method: "DELETE", token });
      setPreview(null);
      setHighValueAck(false);
      await refreshAll();
    } catch (err) {
      setBannerError(extractErrorMessage(err));
    }
  };

  const makePreview = async () => {
    setBannerError("");
    try {
      const p = await apiFetch("/api/orders/preview", { method: "POST", token, body: {} });
      setPreview(p);
      setHighValueAck(false);
      setTab("cart");
    } catch (err) {
      setBannerError(extractErrorMessage(err));
    }
  };

  const reapproveHighValue = async () => {
    if (!preview?.confirmation_id) return;
    setBannerError("");
    try {
      const p = await apiFetch("/api/orders/preview", {
        method: "POST",
        token,
        body: {
          approve_high_value: true,
          high_value_confirmation_id: preview.confirmation_id,
        },
      });
      setPreview(p);
      setBannerInfo("High-value order explicitly re-approved. Click 'Yes, place my order' to submit.");
    } catch (err) {
      setBannerError(extractErrorMessage(err));
    }
  };

  const confirmOrder = async () => {
    if (!preview?.confirmation_id || preview.can_place_order === false) return;
    setBannerError("");
    setBusy(true);
    try {
      const o = await apiFetch("/api/orders", {
        method: "POST",
        token,
        body: { confirmation_id: preview.confirmation_id },
      });
      setMessages((m) => [
        ...m,
        {
          role: "assistant",
          text: `Your order #${o.order_id} from ${o.restaurant_name || "the restaurant"} is placed for ₹${o.total}. Status: ${o.status}.`,
        },
      ]);
      setPreview(null);
      setHighValueAck(false);
      setBannerInfo(`Order #${o.order_id} placed successfully!`);
      await refreshAll();
      setTab("orders");
    } catch (err) {
      setBannerError(extractErrorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  const advanceOrder = async (orderId: number) => {
    setBannerError("");
    try {
      const updated = await apiFetch(`/api/orders/${orderId}/track/advance`, { method: "POST", token });
      setOrders((prev) => prev.map((o) => (o.order_id === orderId ? updated : o)));
    } catch (err) {
      setBannerError(extractErrorMessage(err));
    }
  };

  const cancelOrder = async (orderId: number) => {
    setBannerError("");
    try {
      const updated = await apiFetch(`/api/orders/${orderId}/cancel`, { method: "POST", token });
      setOrders((prev) => prev.map((o) => (o.order_id === orderId ? updated : o)));
      setBannerInfo(`Order #${orderId} cancelled.`);
    } catch (err) {
      setBannerError(extractErrorMessage(err));
    }
  };

  const startLiveTracking = async (orderId: number) => {
    trackingAbortRef.current?.abort();
    const ctrl = new AbortController();
    trackingAbortRef.current = ctrl;
    setTrackingOrderId(orderId);
    setBannerError("");
    try {
      const res = await fetch(`${API}/api/orders/${orderId}/events?simulate=true`, {
        headers: { Authorization: `Bearer ${token}` },
        signal: ctrl.signal,
      });
      if (!res.ok) throw new Error("Unable to start live tracking stream.");
      const reader = res.body!.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const { events, rest } = parseSSEChunks(buf);
        buf = rest;
        for (const ev of events) {
          if (ev.event === "order_status" && ev.data?.order_id) {
            setOrders((prev) => prev.map((o) => (o.order_id === ev.data.order_id ? ev.data : o)));
          }
        }
      }
    } catch (err: any) {
      if (err?.name !== "AbortError") setBannerError(extractErrorMessage(err));
    } finally {
      setTrackingOrderId(null);
    }
  };

  const saveProfile = async (e: FormEvent) => {
    e.preventDefault();
    setProfileSaving(true);
    setBannerError("");
    setBannerInfo("");
    try {
      const address: Record<string, any> = {};
      if (pAddrLabel.trim()) address.label = pAddrLabel.trim();
      if (pLat.trim() !== "" && pLng.trim() !== "") {
        const latNum = Number(pLat);
        const lngNum = Number(pLng);
        if (Number.isNaN(latNum) || Number.isNaN(lngNum)) {
          throw new Error("Latitude and longitude must be valid numbers.");
        }
        address.lat = latNum;
        address.lng = lngNum;
      }
      const updated = await apiFetch("/api/profile", {
        method: "PUT",
        token,
        body: {
          name: pName.trim() || "Twiggy User",
          city: pCity,
          diet: pDiet,
          allergens: pAllergens,
          budget: Number(pBudget) || 500,
          address,
        },
      });
      setProfile(updated);
      setPreview(null);
      setBannerInfo("Profile saved! Safety filters updated immediately.");
      await refreshAll();
    } catch (err) {
      setBannerError(extractErrorMessage(err));
    } finally {
      setProfileSaving(false);
    }
  };

  if (!token) {
    return (
      <main className="login">
        <form className="login-card" onSubmit={handleAuth} noValidate>
          <div className="brand">
            <span className="logo">t.</span>
            <span>
              Twiggy <b>Genie</b>
            </span>
          </div>
          <div className="eyebrow">AI-POWERED FOOD ORDERING</div>
          <h1>
            Good food.
            <br />
            <em>Zero guesswork.</em>
          </h1>
          <p>Order safely with your diet, allergens, budget, and delivery ETA enforced on the server.</p>

          <div className="auth-toggle">
            <button
              type="button"
              className={authMode === "login" ? "active" : ""}
              onClick={() => {
                setAuthMode("login");
                setAuthError("");
              }}
            >
              Sign in
            </button>
            <button
              type="button"
              className={authMode === "signup" ? "active" : ""}
              onClick={() => {
                setAuthMode("signup");
                setAuthError("");
              }}
            >
              Create account
            </button>
          </div>

          {authError && (
            <div className="alert error" role="alert">
              <AlertTriangle size={15} /> <span>{authError}</span>
            </div>
          )}

          {authMode === "signup" && (
            <label>
              Full name
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Aarav Sharma"
                autoComplete="name"
              />
            </label>
          )}

          <label>
            Email
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="you@example.com"
              autoComplete="email"
            />
          </label>

          <label>
            Password
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder={authMode === "signup" ? "At least 8 characters" : "Your password"}
              autoComplete={authMode === "signup" ? "new-password" : "current-password"}
            />
          </label>

          {authMode === "signup" && (
            <>
              <div className="grid-2">
                <label>
                  City
                  <select value={city} onChange={(e) => setCity(e.target.value)}>
                    {CITIES.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  Diet
                  <select value={diet} onChange={(e) => setDiet(e.target.value)}>
                    {DIETS.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.label}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <label>
                Default budget (₹)
                <input
                  type="number"
                  min={50}
                  max={100000}
                  value={budget}
                  onChange={(e) => setBudget(Number(e.target.value))}
                />
              </label>
              <div className="field-label">Allergens to block</div>
              <div className="pill-row">
                {ALLERGENS.map((a) => (
                  <button
                    type="button"
                    key={a}
                    className={allergens.includes(a) ? "pill active" : "pill"}
                    onClick={() => setAllergens(toggleInList(allergens, a))}
                  >
                    {a.replace("_", " ")}
                  </button>
                ))}
              </div>
            </>
          )}

          <button className="primary wide" type="submit" disabled={busy}>
            {busy ? "Please wait…" : authMode === "login" ? "Sign in" : "Create account"}{" "}
            <ArrowUpRight size={17} />
          </button>
        </form>
      </main>
    );
  }

  const renderPreviewCard = (p: any) => {
    if (!p) return null;
    const isHighUnapproved = p.requires_high_value_approval && p.can_place_order === false;
    return (
      <div className={isHighUnapproved ? "preview warning" : "preview"}>
        <div className="preview-head">
          <b>{isHighUnapproved ? "High-value approval required (> ₹2,000)" : "Review your order"}</b>
          <span>₹{p.cart?.total ?? cart.total}</span>
        </div>
        {p.cart?.restaurant_name && (
          <p className="muted-line">
            {p.cart.restaurant_name} · ETA ~{p.cart.eta_minutes ?? "—"} min
            {p.cart.eta_source === "city_centre_proxy" ? " (city-centre estimate)" : ""}
          </p>
        )}
        <ul className="preview-items">
          {(p.cart?.items || []).map((it: CartItem) => (
            <li key={it.dish_id}>
              <span>
                {it.quantity} × {it.name} (₹{it.unit_price})
              </span>
              <b>₹{it.subtotal}</b>
            </li>
          ))}
        </ul>
        {p.warning && (
          <div className="alert warn">
            <AlertTriangle size={14} /> <span>{p.warning}</span>
          </div>
        )}
        {p.budget_warning && (
          <div className="alert warn">
            <AlertTriangle size={14} /> <span>{p.budget_warning}</span>
          </div>
        )}

        {isHighUnapproved ? (
          <div className="hv-box">
            <label className="check-row">
              <input
                type="checkbox"
                checked={highValueAck}
                onChange={(e) => setHighValueAck(e.target.checked)}
              />
              <span>I explicitly approve placing this order above ₹2,000 (total ₹{p.cart?.total}).</span>
            </label>
            <button
              className="primary wide"
              disabled={!highValueAck || busy}
              onClick={reapproveHighValue}
            >
              Approve ₹{p.cart?.total} order <ShieldCheck size={16} />
            </button>
          </div>
        ) : (
          <button className="primary wide" disabled={busy} onClick={confirmOrder}>
            Yes, place my order <ArrowUpRight size={16} />
          </button>
        )}
        <small className="secure-note">
          Confirmation expires in 5 min · ID {String(p.confirmation_id || "").slice(0, 8)}…
        </small>
      </div>
    );
  };

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand">
          <span className="logo">t.</span>
          <span>
            Twiggy <b>Genie</b>
          </span>
        </div>
        <div className="side-label">WORKSPACE</div>
        <button className={tab === "chat" ? "nav active" : "nav"} onClick={() => setTab("chat")}>
          <ChefHat /> Genie chat
        </button>
        <button className={tab === "cart" ? "nav active" : "nav"} onClick={() => setTab("cart")}>
          <ShoppingBag /> Your cart <span className="count">{cart.item_count || 0}</span>
        </button>
        <button className={tab === "orders" ? "nav active" : "nav"} onClick={() => setTab("orders")}>
          <Package /> Orders <span className="count">{orders.length}</span>
        </button>
        <button className={tab === "profile" ? "nav active" : "nav"} onClick={() => setTab("profile")}>
          <UserCircle2 /> Profile
        </button>

        {conversations.length > 0 && (
          <div className="conv-list">
            <div className="side-label">
              RECENT CHATS
              <button className="icon-btn" title="New chat" onClick={startNewChat}>
                <PlusCircle size={14} />
              </button>
            </div>
            {conversations.slice(0, 6).map((c) => (
              <button
                key={c.id}
                className={c.id === conversationId ? "conv-item active" : "conv-item"}
                onClick={() => loadConversation(c.id)}
              >
                {c.title}
              </button>
            ))}
          </div>
        )}

        <div className="side-bottom">
          <div className="profile">
            <div className="avatar">{(profile?.name?.[0] || "G").toUpperCase()}</div>
            <div>
              <b>{profile?.name || "Guest"}</b>
              <small>
                {profile?.diet || "veg"} · {profile?.city || city}
              </small>
            </div>
          </div>
          <button className="logout" onClick={signOut}>
            <LogOut size={16} /> Sign out
          </button>
        </div>
      </aside>

      <main className="main">
        <header>
          <div>
            <div className="eyebrow">TWIGGY / GENIE</div>
            <h2>
              {tab === "chat"
                ? "What are we eating today?"
                : tab === "cart"
                ? "Your basket"
                : tab === "orders"
                ? "Your orders"
                : "Profile & safety"}
            </h2>
          </div>
          <div className="header-right">
            <span className="secure">
              <ShieldCheck size={15} /> {profile?.diet || "veg"}
              {profile?.allergens?.length ? ` · No ${profile.allergens.join(", ")}` : ""}
            </span>
            <span className="city">
              <MapPin size={15} /> {profile?.city}
            </span>
          </div>
        </header>

        {(bannerError || bannerInfo) && (
          <div className="banner-wrap">
            {bannerError && (
              <div className="alert error" role="alert">
                <AlertTriangle size={15} /> <span>{bannerError}</span>
                <button className="dismiss" onClick={() => setBannerError("")}>
                  ×
                </button>
              </div>
            )}
            {bannerInfo && (
              <div className="alert info">
                <CheckCircle2 size={15} /> <span>{bannerInfo}</span>
                <button className="dismiss" onClick={() => setBannerInfo("")}>
                  ×
                </button>
              </div>
            )}
          </div>
        )}

        {tab === "chat" && (
          <div className="chat-layout">
            <section className="chat">
              <div className="welcome">
                <div className="spark">
                  <Sparkles size={17} />
                </div>
                <div>
                  <b>Hey {profile?.name?.split(" ")[0] || "there"}, what sounds good?</b>
                  <p>
                    Budget ₹{profile?.budget ?? 500} · Diet {profile?.diet}
                    {profile?.allergens?.length ? ` · Blocking ${profile.allergens.join(", ")}` : ""}.
                    No order is placed until you explicitly confirm.
                  </p>
                </div>
                <button className="ghost-btn" onClick={startNewChat}>
                  New chat
                </button>
              </div>

              <div className="messages">
                {messages.map((m, i) => (
                  <div className={"message " + m.role} key={i}>
                    <div className="msg-avatar">{m.role === "assistant" ? "✳" : "You"}</div>
                    <div className="bubble">
                      {m.role === "assistant" ? (
                        m.text ? (
                          <MarkdownMessage text={m.text} />
                        ) : m.streaming ? (
                          "…"
                        ) : (
                          ""
                        )
                      ) : (
                        m.text
                      )}
                    </div>
                  </div>
                ))}
                {preview && <div className="inline-preview">{renderPreviewCard(preview)}</div>}
                {busy && (
                  <div className="thinking">
                    <LoaderCircle size={15} className="spin" /> {statusPhase || "Genie is working…"}
                  </div>
                )}
                <div ref={chatEndRef} />
              </div>

              {messages.length <= 2 && (
                <div className="quick-row">
                  {QUICK_PROMPTS.map((qp) => (
                    <button key={qp} className="quick-chip" onClick={() => sendMessage(qp)} disabled={busy}>
                      {qp}
                    </button>
                  ))}
                </div>
              )}

              <div className="composer">
                <input
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={(e) => e.key === "Enter" && sendMessage()}
                  placeholder="Try “spicy veg dinner under ₹300…”"
                />
                <button onClick={() => sendMessage()} disabled={busy || !input.trim()} aria-label="Send">
                  <Send size={18} />
                </button>
              </div>
              <div className="hint">
                Genie uses the authenticated MCP tool server — backend enforces all safety checks.
              </div>
            </section>

            <aside className="right-panel">
              <div className="panel-head">
                <span>MCP TOOL TRACE</span>
                <span className="live-dot">● LIVE</span>
              </div>
              {trace.length ? (
                trace.map((t, i) => (
                  <div className="trace" key={i}>
                    <div className="trace-icon">
                      <Utensils size={14} />
                    </div>
                    <div className="trace-body">
                      <b>{t.name.replaceAll("_", " ")}</b>
                      <small className={t.status === "failed" ? "err-text" : ""}>{t.summary}</small>
                    </div>
                    {t.status === "running" ? (
                      <LoaderCircle size={14} className="spin" />
                    ) : t.status === "failed" ? (
                      <XCircle size={15} className="bad" />
                    ) : (
                      <CheckCircle2 size={15} className="ok" />
                    )}
                  </div>
                ))
              ) : (
                <div className="empty-trace">
                  <div className="trace-illustration">✳</div>
                  <b>Your order journey</b>
                  <p>When Genie calls MCP tools, you’ll see each live action and its status here.</p>
                </div>
              )}

              <div className="panel-card">
                <div className="panel-card-top">
                  <ShoppingBag size={15} /> CART SNAPSHOT
                </div>
                {cart.items?.length ? (
                  <>
                    <small className="muted">{cart.restaurant_name}</small>
                    {cart.items.map((it: CartItem) => (
                      <div className="mini-item" key={it.dish_id}>
                        <span>
                          {it.quantity} × {it.name}
                        </span>
                        <b>₹{it.subtotal}</b>
                      </div>
                    ))}
                    {cart.eta_minutes && (
                      <div className="eta-line">
                        <Clock3 size={12} /> ~{cart.eta_minutes} min{" "}
                        {cart.eta_source === "city_centre_proxy" ? "(est.)" : ""}
                      </div>
                    )}
                  </>
                ) : (
                  <p className="muted">Your cart is waiting for something delicious.</p>
                )}
                <div className="total">
                  <span>Subtotal</span>
                  <b>₹{cart.total || 0}</b>
                </div>
                <button className="secondary wide" onClick={() => setTab("cart")}>
                  Review basket <ArrowUpRight size={15} />
                </button>
              </div>
            </aside>
          </div>
        )}

        {tab === "cart" && (
          <section className="cart-page">
            <div className="cart-box">
              <div className="cart-title">
                <div>
                  <div className="eyebrow">YOUR SELECTION</div>
                  <h3>{cart.restaurant_name || "Basket summary"}</h3>
                </div>
                {cart.items?.length > 0 && (
                  <button className="ghost-btn danger" onClick={clearCart}>
                    <Trash2 size={14} /> Clear
                  </button>
                )}
              </div>

              {cart.safety_issues?.length > 0 && (
                <div className="alert error">
                  <AlertTriangle size={15} />
                  <span>{cart.safety_issues.join(" · ")}</span>
                </div>
              )}

              {cart.items?.length ? (
                cart.items.map((it: CartItem) => (
                  <div className="cart-row" key={it.dish_id}>
                    <div className="food-icon">🍽</div>
                    <div className="food-detail">
                      <b>{it.name}</b>
                      <small>
                        ₹{it.unit_price} each · {it.veg_type} · Spice {it.spice_level ?? 0}/5
                      </small>
                    </div>
                    <div className="qty-ctrl">
                      <button
                        aria-label="Decrease quantity"
                        onClick={() => updateQty(it.dish_id, it.quantity - 1)}
                      >
                        <Minus size={13} />
                      </button>
                      <span>{it.quantity}</span>
                      <button
                        aria-label="Increase quantity"
                        onClick={() => updateQty(it.dish_id, it.quantity + 1)}
                      >
                        <Plus size={13} />
                      </button>
                    </div>
                    <b>₹{it.subtotal}</b>
                  </div>
                ))
              ) : (
                <div className="cart-empty">
                  <ShoppingBag size={30} />
                  <b>Your basket is empty</b>
                  <p>Ask Genie to find something that fits your cravings.</p>
                  <button className="secondary" onClick={() => setTab("chat")}>
                    Explore with Genie
                  </button>
                </div>
              )}

              {cart.items?.length > 0 && (
                <>
                  {cart.eta_minutes && (
                    <div className="eta-banner">
                      <Clock3 size={14} /> Estimated ETA: <b>{cart.eta_minutes} min</b>{" "}
                      {cart.eta_source === "city_centre_proxy"
                        ? "(city-centre proxy — add lat/lng in Profile for precision)"
                        : "(based on your saved coordinates)"}
                    </div>
                  )}
                  <div className="total grand">
                    <span>Total</span>
                    <b>₹{cart.total || 0}</b>
                  </div>
                  {preview ? (
                    renderPreviewCard(preview)
                  ) : (
                    <button className="primary wide" onClick={makePreview}>
                      Preview order <ArrowUpRight size={16} />
                    </button>
                  )}
                </>
              )}
              <p className="hint">
                <ShieldCheck size={13} /> No order is placed until you explicitly confirm.
              </p>
            </div>
          </section>
        )}

        {tab === "orders" && (
          <section className="cart-page">
            <div className="cart-box wide-box">
              <div className="cart-title">
                <div>
                  <div className="eyebrow">ORDER HISTORY & TRACKING</div>
                  <h3>Your orders</h3>
                </div>
                <button className="ghost-btn" onClick={() => refreshAll()}>
                  Refresh
                </button>
              </div>
              {orders.length === 0 ? (
                <div className="cart-empty">
                  <Package size={30} />
                  <b>No orders yet</b>
                  <p>Orders you confirm will show live status tracking here.</p>
                </div>
              ) : (
                orders.map((o) => {
                  const sIdx = STAGES.indexOf(o.status);
                  const isCancelled = o.status === "CANCELLED";
                  const isDone = o.status === "DELIVERED" || isCancelled;
                  return (
                    <div className="order-card" key={o.order_id}>
                      <div className="order-head">
                        <div>
                          <b>
                            Order #{o.order_id} · {o.restaurant_name}
                          </b>
                          <small>
                            {(o.items || []).map((x: any) => `${x.quantity}× ${x.name}`).join(", ")}
                          </small>
                        </div>
                        <div className="order-right">
                          <span className={`badge ${isCancelled ? "cancelled" : o.status === "DELIVERED" ? "done" : ""}`}>
                            {o.status.replaceAll("_", " ")}
                          </span>
                          <b>₹{o.total}</b>
                        </div>
                      </div>
                      {!isCancelled && (
                        <div className="stage-bar">
                          {STAGES.map((st, idx) => (
                            <div key={st} className={idx <= sIdx ? "stage active" : "stage"}>
                              <span />
                              <small>{st.replaceAll("_", " ")}</small>
                            </div>
                          ))}
                        </div>
                      )}
                      {!isDone && (
                        <div className="order-actions">
                          <button
                            className="secondary"
                            onClick={() => startLiveTracking(o.order_id)}
                            disabled={trackingOrderId === o.order_id}
                          >
                            {trackingOrderId === o.order_id ? "Streaming live…" : "Live track (SSE)"}
                          </button>
                          <button className="ghost-btn" onClick={() => advanceOrder(o.order_id)}>
                            Step simulator
                          </button>
                          {o.cancellable && (
                            <button className="ghost-btn danger" onClick={() => cancelOrder(o.order_id)}>
                              Cancel order
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          </section>
        )}

        {tab === "profile" && (
          <section className="cart-page">
            <form className="cart-box wide-box" onSubmit={saveProfile}>
              <div className="cart-title">
                <div>
                  <div className="eyebrow">DIET, ALLERGENS & LOCATION</div>
                  <h3>Your profile</h3>
                </div>
              </div>
              <div className="grid-2">
                <label className="form-label">
                  Name
                  <input value={pName} onChange={(e) => setPName(e.target.value)} />
                </label>
                <label className="form-label">
                  City
                  <select value={pCity} onChange={(e) => setPCity(e.target.value)}>
                    {CITIES.map((c) => (
                      <option key={c} value={c}>
                        {c}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <div className="grid-2">
                <label className="form-label">
                  Diet
                  <select value={pDiet} onChange={(e) => setPDiet(e.target.value)}>
                    {DIETS.map((d) => (
                      <option key={d.id} value={d.id}>
                        {d.label}
                      </option>
                    ))}
                  </select>
                </label>
                <label className="form-label">
                  Default budget (₹)
                  <input
                    type="number"
                    min={50}
                    max={100000}
                    value={pBudget}
                    onChange={(e) => setPBudget(Number(e.target.value))}
                  />
                </label>
              </div>
              <div className="field-label">Allergens blocked on the server</div>
              <div className="pill-row">
                {ALLERGENS.map((a) => (
                  <button
                    type="button"
                    key={a}
                    className={pAllergens.includes(a) ? "pill active" : "pill"}
                    onClick={() => setPAllergens(toggleInList(pAllergens, a))}
                  >
                    {a.replace("_", " ")}
                  </button>
                ))}
              </div>
              <label className="form-label">
                Delivery address label
                <input
                  value={pAddrLabel}
                  onChange={(e) => setPAddrLabel(e.target.value)}
                  placeholder="Home — Indiranagar"
                />
              </label>
              <div className="grid-2">
                <label className="form-label">
                  Latitude (optional, for ETA)
                  <input
                    value={pLat}
                    onChange={(e) => setPLat(e.target.value)}
                    placeholder="12.9716"
                  />
                </label>
                <label className="form-label">
                  Longitude (optional, for ETA)
                  <input
                    value={pLng}
                    onChange={(e) => setPLng(e.target.value)}
                    placeholder="77.5946"
                  />
                </label>
              </div>
              <button className="primary wide" type="submit" disabled={profileSaving}>
                {profileSaving ? "Saving…" : "Save profile"}
              </button>

              {prefs && prefs.total_past_orders > 0 && (
                <div className="prefs-box">
                  <div className="eyebrow">VERIFIED PREFERENCE MEMORY (FROM YOUR ORDERS)</div>
                  <p className="muted">
                    {prefs.total_past_orders} past order(s) analyzed
                    {prefs.average_spice_level !== null ? ` · Avg spice ${prefs.average_spice_level}/5` : ""}
                  </p>
                  {prefs.favorite_dishes?.length > 0 && (
                    <div className="mini-list">
                      {prefs.favorite_dishes.map((d: any) => (
                        <span key={d.dish_id} className="pill active">
                          {d.name} ({d.times_ordered}×)
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </form>
          </section>
        )}
      </main>
    </div>
  );
}
