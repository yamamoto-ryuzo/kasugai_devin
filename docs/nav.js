(() => {
  const base = new URL(".", document.currentScript.src);
  const groups = [
    {
      title: "概要",
      items: [{ href: "index.html", text: "全体像" }]
    },
    {
      title: "使い方 / USER GUIDE",
      items: [
        { href: "use/1-1-課題登録.html", text: "1-1 課題を登録する" },
        { href: "use/1-2-優先順位.html", text: "1-2 優先順位と状態" },
        { href: "use/1-3-メインAI運用.html", text: "1-3 メインAIの運用" },
        { href: "use/1-4-判断待ち.html", text: "1-4 判断待ち・通知" },
        { href: "use/1-5-引き継ぎ.html", text: "1-5 停止後の再開" },
        { href: "use/1-6-GUIとACP.html", text: "1-6 GUI / EXE / ACP" },
        { href: "use/1-7-自動再開.html", text: "1-7 利用上限後の自動再開" }
      ]
    },
    {
      title: "技術資料 / TECH",
      items: [
        { href: "tech/1-1-システム構成.html", text: "1-1 システム構成" },
        { href: "tech/1-2-キュー仕様.html", text: "1-2 キューと優先順位" },
        { href: "tech/1-3-スキル統合.html", text: "1-3 スキルの統合" },
        { href: "tech/1-4-ACP接続.html", text: "1-4 ACP接続と安全性" },
        { href: "tech/1-5-設定.html", text: "1-5 設定・CLI" }
      ]
    }
  ];

  const nav = document.getElementById("doc-nav");
  if (!nav) return;
  nav.innerHTML = `<a class="nav-brand" href="${base}index.html">OPERATIONS SYSTEM<span>KASUGAI Devin</span></a>`;
  for (const group of groups) {
    const section = document.createElement("section");
    section.className = "nav-group";
    const heading = document.createElement("span");
    heading.className = "nav-heading";
    heading.textContent = group.title;
    section.append(heading);
    for (const item of group.items) {
      const link = document.createElement("a");
      const href = new URL(item.href, base);
      link.href = href.href;
      link.textContent = item.text;
      if (href.pathname === location.pathname) link.classList.add("active");
      section.append(link);
    }
    nav.append(section);
  }
  const back = document.createElement("a");
  back.className = "nav-back";
  back.href = new URL("../README.md", base).href;
  back.textContent = "Repository guide";
  nav.append(back);
})();
