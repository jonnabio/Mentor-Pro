"use strict";
const id = name => document.getElementById(name);
let revision;
const usd = amount => "$" + Number(amount).toFixed(8);
async function refresh(save) {
  const form = id("settings");
  const policy = Object.fromEntries([...new FormData(form)].map(([name,value]) => [name,Number(value)]));
  const usage = id("usage");
  try {
    const response = await fetch("/api/admin/limits", {
      method: save ? "PUT" : "GET", cache: "no-store",
      headers: {"Content-Type":"application/json","X-Tutor-Token":sessionStorage.getItem("mentorpro.tutor") || "",
                "X-Admin-Key":id("key").value}, body: save ? JSON.stringify({revision,policy}) : undefined
    });
    if (!response.ok) throw new Error(response.status === 403 ? "Verifique su sesión de tutor y clave de administración."
      : "Revise los valores y consulte de nuevo antes de guardar.");
    const data = await response.json();
    revision = data.revision;
    for (const [key,value] of Object.entries(data.policy)) form.elements.namedItem(key).value = value;
    const line = (tag,text) => {
      const node = document.createElement(tag);
      node.textContent = text;
      usage.append(node);
    };
    usage.replaceChildren();
    line("h2","Consumo de hoy · UTC");
    line("p",data.day.requests+" solicitudes · "+data.remaining_requests+" restantes");
    line("p","Pagado "+usd(data.day.paid_usd)+" · Reservado o incierto "+
      usd(data.day.paid_exposure_usd-data.day.paid_usd)+" · Disponible "+usd(data.remaining_usd));
    const low = (left,cap) => left <= cap*data.policy.warning_percent/100;
    if (low(data.remaining_usd,data.policy.daily_usd) || low(data.remaining_requests,data.policy.daily_requests))
      line("strong","Advertencia de saldo diario bajo");
    for (const p of data.parents) {
      line("h3",p.id+" · hasta "+new Date(p.expires).toLocaleString());
      line("p","Pagado "+usd(p.actual_usd)+" · Pendiente "+usd(p.liability_usd)+" · Disponible "+
        usd(p.remaining_usd)+" de "+usd(p.cap)+" · "+p.calls+" solicitudes, "+p.remaining_calls+" restantes");
      if (low(p.remaining_usd,p.cap) || low(p.remaining_calls,p.calls+p.remaining_calls))
        line("strong","Advertencia de saldo bajo para este lote");
    }
    id("notice").textContent = (save ? "Límites guardados" : "Consulta completada")+" · Revisión "+revision;
    form.hidden = usage.hidden = false;
  } catch (error) {
    form.hidden = usage.hidden = true;
    id("notice").textContent = error.message;
  }
}
id("access").onsubmit = event => {event.preventDefault(); refresh(false);};
id("settings").onsubmit = event => {event.preventDefault(); refresh(true);};
