import { useMemo, useState } from "react";
import type { LoginAccountList } from "./bridge";
import type { Settings } from "./types";

const isOfficialChannel = (channel: string) => {
  const norm = channel.trim().toLowerCase();
  return ["netease", "official", "netease_global", "pc"].includes(norm)
    || ["官服", "官方", "网易", "网易官服"].includes(channel.trim());
};

export default function AccountManagerTab({
  language,
  accounts,
  selectedUuid,
  busy,
  saving,
  notice,
  error,
  proxyDot,
  proxyLabel,
  onSelect,
  onClearDefault,
  onRename,
  onDelete,
  onSync,
  onRefresh,
}: {
  language: Settings["app"]["language"];
  accounts: LoginAccountList | null;
  selectedUuid: string;
  busy: boolean;
  saving: boolean;
  notice: string;
  error: string;
  proxyDot: string;
  proxyLabel: string;
  onSelect: (uuid: string) => void;
  onClearDefault: () => void;
  onRename: (uuid: string, newName: string) => Promise<boolean>;
  onDelete: (uuid: string) => Promise<boolean>;
  onSync: () => void;
  onRefresh: () => void;
}) {
  const zh = language === "zh-CN";
  const [query, setQuery] = useState("");
  const [editingUuid, setEditingUuid] = useState<string | null>(null);
  const [draftName, setDraftName] = useState("");
  const [confirmDeleteUuid, setConfirmDeleteUuid] = useState<string | null>(null);

  const items = useMemo(() => {
    const all = accounts?.accounts ?? [];
    const q = query.trim().toLowerCase();
    if (!q) return all;
    return all.filter((item) =>
      `${item.name} ${item.channel} ${item.uuid}`.toLowerCase().includes(q)
    );
  }, [accounts, query]);

  const submitRename = async (uuid: string) => {
    if (!draftName.trim()) return;
    const ok = await onRename(uuid, draftName.trim());
    if (ok) {
      setEditingUuid(null);
      setDraftName("");
    }
  };

  return (
    <section className="launcher-panel account-manager" aria-label={zh ? "统一账号管理" : "Account manager"}>
      <div className="account-manager-head">
        <div className="account-manager-summary">
          <span className="account-manager-title">{zh ? "IDV-LOGIN 账号库" : "IDV-LOGIN accounts"}</span>
          <span className="launcher-count">{accounts?.accounts.length ?? 0}</span>
          <span className="account-proxy-pill"><span className={`dot ${proxyDot}`} aria-hidden="true" />{proxyLabel}</span>
        </div>
        <div className="account-manager-tools">
          <input
            type="search"
            className="account-search"
            placeholder={zh ? "搜索名称 / 渠道 / UUID" : "Search name / channel / UUID"}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <button type="button" disabled={busy || saving} onClick={onSync}>
            {busy ? (zh ? "处理中…" : "Working…") : (zh ? "同步原生" : "Sync native")}
          </button>
          <button type="button" disabled={busy || saving} onClick={onRefresh}>
            {zh ? "刷新" : "Refresh"}
          </button>
          <button type="button" disabled={busy || saving || !selectedUuid} onClick={onClearDefault}>
            {zh ? "跟随默认" : "Use default"}
          </button>
        </div>
      </div>

      {(notice || error) && (
        <div className={`account-manager-banner${error ? " is-error" : ""}`} role={error ? "alert" : "status"}>
          {error || notice}
        </div>
      )}

      {items.length === 0 ? (
        <div className="account-manager-empty">
          {accounts?.accounts.length
            ? (zh ? "没有匹配的账号记录。" : "No matching accounts.")
            : (zh ? "账号库为空或尚未读取。请点击“同步原生”，或先在原生 IDV-LOGIN 登录一次。" : "No accounts loaded yet. Click Sync native or sign in with IDV-LOGIN once.")}
        </div>
      ) : (
        <div className="account-list">
          {items.map((account) => {
            const active = account.uuid === selectedUuid;
            const official = isOfficialChannel(account.channel);
            const editing = editingUuid === account.uuid;
            const confirmingDelete = confirmDeleteUuid === account.uuid;
            return (
              <div key={account.uuid} className={`account-row${active ? " is-active" : ""}`}>
                <div className="account-row-main">
                  {editing ? (
                    <div className="account-rename-form">
                      <input
                        type="text"
                        value={draftName}
                        autoFocus
                        onChange={(event) => setDraftName(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") void submitRename(account.uuid);
                          if (event.key === "Escape") { setEditingUuid(null); setDraftName(""); }
                        }}
                      />
                      <button type="button" disabled={saving || !draftName.trim()} onClick={() => void submitRename(account.uuid)}>{zh ? "保存" : "Save"}</button>
                      <button type="button" onClick={() => { setEditingUuid(null); setDraftName(""); }}>{zh ? "取消" : "Cancel"}</button>
                    </div>
                  ) : (
                    <div className="account-row-title-line">
                      <span className="account-row-name">{account.name}</span>
                      {account.channel && (
                        <span className={`account-badge${official ? " is-official" : ""}`}>
                          {official ? (zh ? `官服 · ${account.channel}` : `Official · ${account.channel}`) : account.channel}
                        </span>
                      )}
                      {active && <span className="account-badge is-selected">{zh ? "当前启动" : "Selected"}</span>}
                      {account.included && <span className="account-badge">{zh ? "已导入" : "Imported"}</span>}
                    </div>
                  )}
                  <div className="account-row-meta">
                    <span title={account.uuid}>UUID: {account.uuid.slice(0, 18)}{account.uuid.length > 18 ? "…" : ""}</span>
                    {account.lastLoginTime && <span>{zh ? "最近登录：" : "Last: "}{account.lastLoginTime}</span>}
                    {official && <span>{zh ? "启动时自动跳过渠道刷新" : "Skips channel refresh on launch"}</span>}
                  </div>
                </div>
                <div className="account-row-actions">
                  <button type="button" disabled={saving || active} onClick={() => onSelect(account.uuid)}>
                    {active ? (zh ? "已选定" : "Active") : (zh ? "设为启动" : "Use")}
                  </button>
                  <button type="button" disabled={saving || editing} onClick={() => { setEditingUuid(account.uuid); setDraftName(account.name); setConfirmDeleteUuid(null); }}>
                    {zh ? "改名" : "Rename"}
                  </button>
                  {confirmingDelete ? (
                    <>
                      <button type="button" className="is-danger" disabled={saving} onClick={() => {
                        void onDelete(account.uuid).then((ok) => { if (ok) setConfirmDeleteUuid(null); });
                      }}>{zh ? "确认删除" : "Confirm"}</button>
                      <button type="button" onClick={() => setConfirmDeleteUuid(null)}>{zh ? "取消" : "Cancel"}</button>
                    </>
                  ) : (
                    <button type="button" className="is-danger-ghost" disabled={saving} onClick={() => { setConfirmDeleteUuid(account.uuid); setEditingUuid(null); }}>
                      {zh ? "删除" : "Delete"}
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      <div className="account-manager-foot">
        {zh
          ? "说明：日常切号、设默认、改名、删除与原生同步均已整合在此处。首次扫码导入全新渠道服账号时，仍需使用原生 IDV-LOGIN 工具登录后点击“同步原生”。官服账号启动时自动跳过渠道缓存校验，避免误报代理不可用。"
          : "Switch, rename, delete, and sync accounts here. QR-code sign-in for brand-new channel accounts still uses native IDV-LOGIN followed by Sync native."}
      </div>
    </section>
  );
}
