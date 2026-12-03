// SPDX-License-Identifier: AGPL-3.0-or-later
(function(){
  var $=function(s,r){return Array.prototype.slice.call((r||document).querySelectorAll(s))};
  var meldung=document.getElementById("meldung"), leer=document.getElementById("leer"), zurueck=document.querySelector(".zurueck");
  function sag(t){meldung.textContent="";setTimeout(function(){meldung.textContent=t},50)}
  function liste(t,k){return (t.getAttribute(k)||"").split(" ")}
  function trifft(werte,gewaehlt){return !gewaehlt.length||werte.some(function(w){return gewaehlt.indexOf(w)>-1})}

  /* Filter: innerhalb einer Gruppe ODER, zwischen den Gruppen UND */
  function filtern(){
    var an={kat:[],kanal:[]};
    $(".chip[aria-pressed=true]").forEach(function(c){an[c.dataset.filter].push(c.dataset.wert)});
    var n=0;
    $(".termin").forEach(function(t){
      var ok=trifft(liste(t,"data-kats"),an.kat)&&trifft(liste(t,"data-kanal"),an.kanal);
      t.hidden=!ok; if(ok)n++;
    });
    $(".tag").forEach(function(g){g.hidden=!g.querySelector(".termin:not([hidden])")});
    if(leer)leer.hidden=n>0;
    if(zurueck)zurueck.hidden=!(an.kat.length||an.kanal.length);
    sag(n+(n===1?" Termin":" Termine")+" angezeigt");
  }
  $(".chip").forEach(function(c){c.addEventListener("click",function(){
    c.setAttribute("aria-pressed",c.getAttribute("aria-pressed")!=="true"); filtern();
  })});
  if(zurueck)zurueck.addEventListener("click",function(){$(".chip").forEach(function(c){c.setAttribute("aria-pressed","false")});filtern()});

  /* Kopieren */
  function kopiere(text,knopf){
    var fertig=function(){var alt=knopf.textContent;knopf.textContent="Kopiert ✓";sag("Adresse kopiert");setTimeout(function(){knopf.textContent=alt},2000)};
    if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(text).then(fertig,function(){window.prompt("Adresse kopieren:",text)})}
    else{window.prompt("Adresse kopieren:",text)}
  }
  $("[data-copy]").forEach(function(b){b.addEventListener("click",function(){kopiere(b.dataset.copy,b)})});
  $(".adresse input").forEach(function(i){i.addEventListener("focus",function(){i.select()})});

  /* Jemanden mitnehmen: natives Teilen, sonst bleibt der mailto-Link */
  $("[data-teilen]").forEach(function(a){a.addEventListener("click",function(ev){
    if(navigator.share){ev.preventDefault();navigator.share({text:a.dataset.teilen}).catch(function(){})}
  })});

  /* Zuletzt geprüft: letzter erfolgreicher Lauf laut GitHub-API (ohne Antwort: nichts) */
  var geprueft=document.getElementById("geprueft");
  if(geprueft&&window.fetch){
    fetch(geprueft.dataset.api,{headers:{Accept:"application/vnd.github+json"}})
      .then(function(r){return r.ok?r.json():null})
      .then(function(d){
        var lauf=d&&d.workflow_runs&&d.workflow_runs[0];
        var t=lauf&&new Date(lauf.updated_at);
        if(!t||isNaN(t))return;
        var tz={timeZone:"Europe/Berlin"};
        var tag=function(x){return x.toLocaleDateString("de-DE",tz)};
        var zeit=t.toLocaleTimeString("de-DE",{timeZone:"Europe/Berlin",hour:"2-digit",minute:"2-digit"});
        var datum=tag(t)===tag(new Date())?"":t.toLocaleDateString("de-DE",{timeZone:"Europe/Berlin",weekday:"short",day:"numeric",month:"numeric"}).replace(".,","")+", ";
        geprueft.textContent=" · zuletzt geprüft: "+datum+zeit+" Uhr";
        geprueft.hidden=false;
      })["catch"](function(){});
  }

  var drucken=document.getElementById("drucken");
  if(drucken)drucken.addEventListener("click",function(){window.print()});
})();
