// 客戶入口工作區的端對端情境。由 WorkspaceE2ETests（xUnit）啟動伺服器、建立租戶與成員後呼叫，不單獨執行。
// 輸入全走環境變數；每個步驟印一行 OK／FAIL，任何一步失敗就以非零結束碼收尾，並把失敗當下的畫面存進 E2E_SHOTS。
import { chromium } from "playwright";

const env = (name) => {
    const value = process.env[name];
    if (!value) throw new Error(`缺少環境變數 ${name}`);
    return value;
};
const base = env("E2E_BASE");
const tenant = env("E2E_TENANT");
const email = env("E2E_EMAIL");
const initial = env("E2E_INITIAL");
const next = env("E2E_NEW_PASSWORD");
const shots = process.env.E2E_SHOTS;
const scenario = process.argv[2];
const question = process.env.E2E_QUESTION ?? "露天燃燒如何處罰";
const timeout = 15_000;

// 瀏覽器自己對跨頁轉場（@view-transition）的取消：頁面換掉時的正常現象，不是我們的錯誤；
// 訊息依 Chromium 版本不同（「was skipped」「was aborted because of invalid state …」），所以整族比對。
const knownNoise = [/^pageerror: Transition was (skipped|aborted)/];

const browser = await chromium.launch({ executablePath: process.env.E2E_CHROMIUM || undefined });
const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
const page = await context.newPage();
const problems = [];
page.on("pageerror", (error) => problems.push(`pageerror: ${error.message} @ ${(error.stack ?? "").split("\n").slice(1, 5).map((line) => line.trim().replace(/^at /, "").replace(/https?:\/\/[^/]+/, "")).join(" ← ")}`));
page.on("console", (message) => {
    if (message.type() === "error") problems.push(`console: ${message.text().slice(0, 200)}`);
});

let current = "start";
const step = async (name, action) => {
    current = name;
    await action();
    console.log(`OK   ${name}`);
};

// 輪詢到條件成立；逾時就丟出說明。Playwright 的 locator 斷言在 @playwright/test，這裡只需要這一個。
const until = async (what, probe) => {
    const deadline = Date.now() + timeout;
    let last;
    while (Date.now() < deadline) {
        last = await probe();
        if (last === true) return;
        await page.waitForTimeout(100);
    }
    throw new Error(`${what}（最後的狀態：${JSON.stringify(last)}）`);
};

const turns = () => page.locator(".ep-turn");
// 還在等結果的回合：看元件在等待狀態專屬的容器，不看提示文字——等待時的文字隨階段變（理解追問、找到 N 條、核對出處），
// 只比對其中一種會在其他階段誤判成已回答；列出條文時的「找到 N 條」也是 ep-status，所以也不能用 ep-status 判斷。
const pending = () => page.locator(".ep-turn .ep-turn-pending");

/** 預先渲染的頁面在 circuit 連上之前，輸入框是停用的；可用了，就是 circuit 已經接手。 */
const circuitConnected = () =>
    until("circuit 沒有連上（輸入框一直是停用的）", async () => await page.locator("#query").isEnabled().catch(() => false));

const answered = (count) =>
    until(`應有 ${count} 個已回答的回合`, async () => (await turns().count()) === count && (await pending().count()) === 0);

const submit = async (text) => {
    await page.fill("#query", text);
    await page.click("button.ep-send");
};

const signIn = async () => {
    await page.goto(`${base}/portal/${tenant}/login`);
    await page.fill("input[name='Input.Email']", email);
    await page.fill("input[name='Input.Password']", initial);
    await page.click("form:has(input[name='Input.Email']) button[type=submit]");
    await page.waitForURL(/\/password$/, { timeout });

    await page.fill("input[name='Input.Current']", initial);
    await page.fill("input[name='Input.New']", next);
    await page.fill("input[name='Input.Confirm']", next);
    await page.click("form:has(input[name='Input.New']) button[type=submit]");
    await page.waitForURL(new RegExp(`/portal/${tenant}$`), { timeout });
    await circuitConnected();
};

const scenarios = {
    // 登入、問、接著問、重新整理、開新對話、回舊對話、不存在的對話。
    async flow() {
        await step("登入後 circuit 認得這位成員（沒有被導去後台登入）", async () => {
            await signIn();
            if (page.url().includes("/ui/login")) throw new Error(`被導去後台登入：${page.url()}`);
            await until("應是還沒問的空畫面", async () => (await page.locator(".ep-ask[data-state='empty']").count()) === 1);
        });
        await step("問第一題：回答帶出處，網址換成這串對話，且輸入框上方不再出現「新增對話」按鈕", async () => {
            await submit(question);
            await answered(1);
            await until("網址應是 /c/{id}", async () => /\/c\/[0-9a-f-]{36}$/.test(page.url()));
            if ((await page.locator(".ep-composer-form .ep-new-chat").count()) !== 0)
                throw new Error("輸入框上方不應再渲染「新增對話」按鈕");
            if ((await page.locator(".ep-composer-footer").count()) !== 1)
                throw new Error("輸入框應渲染整合底部列（.ep-composer-footer）");
            const text = await turns().first().innerText();
            if (!text.includes(question) || !text.includes("L1")) throw new Error(`回合內容不對：${text}`);
        });
        await step("送出後輸入框清空且取得焦點", async () => {
            await until("輸入框應清空並取得焦點", async () =>
                (await page.inputValue("#query")) === "" && (await page.evaluate(() => document.activeElement?.id)) === "query");
        });
        let conversationUrl;
        await step("接著問：同一串對話，側欄只有這一串", async () => {
            conversationUrl = page.url();
            await page.keyboard.type(question);
            await page.keyboard.press("Enter");
            await answered(2);
            if (page.url() !== conversationUrl) throw new Error(`對話網址變了：${conversationUrl} → ${page.url()}`);
            await until("側欄應只有一則最近對話", async () => (await page.locator(".ep-recent-link").count()) === 1);
        });
        await step("重新整理：從歷史還原兩個回合", async () => {
            await page.reload();
            await circuitConnected();
            await until("應還原兩個回合", async () => (await turns().count()) === 2);
        });
        await step("側欄的「新增對話」開新對話、最近對話回到舊的那一串", async () => {
            await page.click(`a.ep-side-new-chat[href='/portal/${tenant}']`);
            await until("應是空畫面", async () => (await page.locator(".ep-ask[data-state='empty']").count()) === 1);
            await page.click(".ep-recent-link");
            await until("應回到兩個回合", async () => (await turns().count()) === 2);
        });
        await step("不存在的對話是同一個「找不到」畫面", async () => {
            await page.goto(`${base}/portal/${tenant}/c/00000000-0000-4000-8000-000000000000`);
            await until("應顯示找不到", async () => (await page.locator("body").innerText()).includes("找不到這個對話"));
        });
    },

    // 側欄的對話選單（原生 popover 加普通表單）：釘選、重新命名、點進去接續（帶著前文再問）、刪除。
    async "history-menu"() {
        const menuOf = () => page.locator(".ep-recent-item").first();
        const openMenu = async (item = menuOf()) => {
            await item.locator(".ep-recent-more").click();
            await until("選單應該打開", async () => (await page.locator(".ep-conv-menu:popover-open").count()) === 1);
        };
        // 表單送出後是整頁導回原來的頁面：等 circuit 重新接上。
        const reloaded = async () => {
            await page.waitForLoadState("load");
            await circuitConnected();
        };

        await step("登入並問第一題", async () => {
            await signIn();
            await submit(question);
            await answered(1);
            await until("網址應是 /c/{id}", async () => /\/c\/[0-9a-f-]{36}$/.test(page.url()));
            // 失敗時要看得到側欄實際有什麼：只回 false 看不出是沒更新還是多了一串。
            await until("側欄應有這一串", async () => {
                const count = await page.locator(".ep-recent-link").count();
                return count === 1 ? true : { count, side: (await page.locator(".ep-side").innerText().catch(() => "")).slice(0, 200) };
            });
        });
        const conversationUrl = page.url();

        await step("釘選：側欄那一列多一個圖釘（沒有分組），停留在同一頁", async () => {
            await openMenu();
            await page.locator(".ep-conv-menu button", { hasText: /^釘選$/ }).click();
            await reloaded();
            await until("應有已釘選的列", async () =>
                (await page.locator(".ep-recent-link .ep-icon").count()) === 1 &&
                (await page.locator(".ep-recent .ep-side-group").count()) === 0);
            if (page.url() !== conversationUrl) throw new Error(`釘選後網址變了：${conversationUrl} → ${page.url()}`);
        });

        await step("重新命名：側欄與標題換成新名字", async () => {
            await openMenu();
            await page.locator(".ep-conv-rename input[name='title']").fill("我的稽查案");
            await page.locator(".ep-conv-rename input[name='title']").press("Enter");
            await reloaded();
            await until("側欄應顯示新標題", async () => (await page.locator(".ep-recent-link").first().innerText()).includes("我的稽查案"));
        });

        await step("分叉：前往複製出來的新一串，側欄多一筆、標題帶（分叉）", async () => {
            await openMenu();
            await page.locator(".ep-conv-menu button", { hasText: /^分叉$/ }).click();
            await reloaded();
            await until("網址應是另一串 /c/{id}", async () => /\/c\/[0-9a-f-]{36}$/.test(page.url()) && page.url() !== conversationUrl);
            await until("新的一串應有同樣的一個回合", async () => (await turns().count()) === 1);
            await until("側欄應有兩串，其中一串帶（分叉）", async () =>
                (await page.locator(".ep-recent-link").count()) === 2 && (await page.locator(".ep-recent-link", { hasText: "（分叉）" }).count()) === 1);
        });

        await step("封存：從側欄移到已封存檢視，取消封存就回來", async () => {
            const forkItem = () => page.locator(".ep-recent-item", { hasText: "（分叉）" });
            await openMenu(forkItem());
            await page.locator(".ep-conv-menu:popover-open button", { hasText: /^封存$/ }).click();
            await reloaded();
            await until("封存正在看的那串應回首頁", async () => page.url() === `${base}/portal/${tenant}`);
            await until("側欄應只剩原本那串", async () => (await page.locator(".ep-recent-link").count()) === 1);

            await page.goto(`${base}/portal/${tenant}/history?view=archived`);
            await until("已封存檢視應列出分叉", async () => (await page.locator(".ep-history-link", { hasText: "（分叉）" }).count()) === 1);
            await page.locator(".ep-history-item .ep-recent-more").first().click();
            await page.locator(".ep-conv-menu:popover-open button", { hasText: /^取消封存$/ }).click();
            await page.waitForLoadState("load");
            await until("取消封存後已封存檢視應是空的", async () => (await page.locator(".ep-history-link").count()) === 0);

            await page.goto(`${base}/portal/${tenant}/history`);
            await until("取消封存後預設列表應有兩串", async () => (await page.locator(".ep-history-link").count()) === 2);
            // 把分叉再封存起來，後面的步驟仍是只有一串的側欄。
            await page.locator(".ep-history-item", { hasText: "（分叉）" }).locator(".ep-recent-more").click();
            await page.locator(".ep-conv-menu:popover-open button", { hasText: /^封存$/ }).click();
            await page.waitForLoadState("load");
            await page.goto(conversationUrl);
            await circuitConnected();
            await until("側欄應只剩原本那串", async () => (await page.locator(".ep-recent-link").count()) === 1);
        });

        await step("搜尋：側欄沒有篩選框；點對話清單標題旁的圖示到紀錄頁，/ 鍵聚焦標題搜尋框", async () => {
            if ((await page.locator("input[data-recent-filter]").count()) !== 0) throw new Error("側欄不該有篩選框");
            await page.locator(".ep-history-filter").click();
            await until("應到對話紀錄頁", async () => page.url().endsWith("/history"));
            await page.locator("body").click({ position: { x: 5, y: 300 } });
            await page.keyboard.press("/");
            await until("按 / 應聚焦標題搜尋框", async () =>
                (await page.evaluate(() => document.activeElement?.id)) === "history-q");
        });

        await step("離開再從側欄點回來：還原回合，接著問會帶著前文", async () => {
            await page.click(`a.ep-side-new-chat[href='/portal/${tenant}']`);
            await until("應是空畫面", async () => (await page.locator(".ep-ask[data-state='empty']").count()) === 1);
            await page.click(".ep-recent-link");
            await until("應還原一個回合", async () => (await turns().count()) === 1);
            await submit("那罰款多少"); // 單獨看沒有證據；有前文才會被改寫成可檢索的問句
            await answered(2);
            const text = await turns().last().innerText();
            if (!text.includes("L1")) throw new Error(`追問沒有得到有出處的回答：${text}`);
        });

        await step("追問前檢查回答工具列：複製回答、法源依據抽屜與針對本條追問", async () => {
            const lastTurn = turns().last();
            const copyBtn = lastTurn.locator(".ep-answer-action[data-copy-target]");
            await copyBtn.click();
            await until("複製後應顯示已複製", async () => (await copyBtn.innerText()).includes("已複製"));
            await lastTurn.locator(".ep-answer-action", { hasText: "法源依據" }).click();
            await until("點工具列應開啟右側條文抽屜", async () => (await page.locator(".ep-drawer-panel").count()) === 1);
            await page.click(".ep-drawer-iri-btn");
            await until("點擊條文索引碼膠囊應顯示已複製", async () =>
                await page.locator(".ep-drawer-iri-btn[data-done-now]").count() === 1 &&
                (await page.locator(".ep-drawer-iri-btn").innerText()).includes("已複製"));
            await page.click(".ep-drawer-close");
            await until("關閉後抽屜應收起", async () => (await page.locator(".ep-drawer-panel").count()) === 0);
            await lastTurn.locator(".ep-answer-action", { hasText: "法源依據" }).click();
            await until("再次開啟右側條文抽屜", async () => (await page.locator(".ep-drawer-panel").count()) === 1);
            await page.locator("body").click({ position: { x: 5, y: 300 } });
            await until("點抽屜外面應收起", async () => (await page.locator(".ep-drawer-panel").count()) === 0);
            await lastTurn.locator(".ep-answer-action", { hasText: "法源依據" }).click();
            await until("再次開啟右側條文抽屜", async () => (await page.locator(".ep-drawer-panel").count()) === 1);
            await until("開啟後焦點應在抽屜裡", async () =>
                await page.evaluate(() => document.querySelector(".ep-drawer-panel")?.contains(document.activeElement) ?? false));
            await page.keyboard.press("Escape");
            await until("Esc 應收起抽屜", async () => (await page.locator(".ep-drawer-panel").count()) === 0);
            await lastTurn.locator(".ep-answer-action", { hasText: "法源依據" }).click();
            await until("再次開啟右側條文抽屜", async () => (await page.locator(".ep-drawer-panel").count()) === 1);
            await page.click(".ep-drawer-followup");
            await until("針對本條追問應收起抽屜並預填輸入框", async () =>
                (await page.locator(".ep-drawer-panel").count()) === 0 &&
                (await page.inputValue("#query")).includes("空氣污染防制法"));
            await page.fill("#query", "");
        });

        await step("對話紀錄頁即時篩選、Esc 還原與網址 ?q= 預填", async () => {
            await page.goto(`${base}/portal/${tenant}/history`);
            const historyFilter = page.locator("input[data-history-filter]");
            await historyFilter.fill("不存在的關鍵字");
            await until("不符時應隱藏清單並顯示空狀態", async () =>
                (await page.locator("[data-history-item]:visible").count()) === 0 && await page.locator("[data-history-empty]").isVisible());
            await historyFilter.press("Escape");
            await until("Esc 應還原紀錄清單", async () =>
                (await page.locator("[data-history-item]:visible").count()) === 1 && !(await page.locator("[data-history-empty]").isVisible()));
            await page.goto(`${base}/portal/${tenant}?q=${encodeURIComponent("噪音管制標準第5條")}`);
            await circuitConnected();
            await until("網址 ?q= 應預填輸入框", async () => (await page.inputValue("#query")) === "噪音管制標準第5條");
            await page.goto(conversationUrl);
            await circuitConnected();
        });

        await step("刪除：要先確認，刪掉後回首頁、側欄沒有這一串", async () => {
            await openMenu();
            await page.locator(".ep-conv-menu .ep-menu-danger").click();
            await until("應出現確認", async () => (await page.locator(".ep-conv-confirm:popover-open").count()) === 1);
            await page.locator(".ep-conv-confirm button[type=submit]").click();
            await reloaded();
            await until("應回到新對話", async () => page.url() === `${base}/portal/${tenant}`);
            await until("側欄不該再有對話", async () => (await page.locator(".ep-recent-link").count()) === 0);
            await page.goto(conversationUrl);
            await until("舊網址應是找不到", async () => (await page.locator("body").innerText()).includes("找不到這個對話"));
        });
    },

    // 拒答：回合留著、說明原因，之後還能再問。
    async refusal() {
        await step("登入", signIn);
        await step("不在範圍內的問題被拒答，回合留著並說明原因", async () => {
            await submit("完全不在範圍內的問題");
            await answered(1);
            if ((await turns().first().locator(".ep-alert").count()) === 0) throw new Error("拒答沒有說明");
        });
        await step("之後還能再問", async () => {
            await submit(question);
            await answered(2);
            const text = await turns().last().innerText();
            if (!text.includes("L1")) throw new Error(`第二個回合沒有出處：${text}`);
        });
    },

    // 沒有同意模型：只列條文。
    async search() {
        await step("登入", signIn);
        await step("只列有出處的條文", async () => {
            await submit("噪音管制標準");
            await answered(1);
            const text = await turns().first().innerText();
            if (!text.includes("《")) throw new Error(`沒有列出條文：${text}`);
        });
    },

    // 外殼換頁不動：在互動頁（工作區）與靜態頁（成員、帳號）之間來回，頂欄與側欄的位置與大小一模一樣；<html> 上由腳本管的
    // data-js 與收合的 data-side 不被強化導覽抹掉（沒有任何一格畫面缺它們）；期間外殼的元素沒有版面位移。
    // 靜態頁沒有 MudBlazor 的樣式表，互動頁有：這一條守的是兩種頁面的外殼是同一個，換頁不內縮、不跳。
    async shell() {
        await page.addInitScript(() => {
            window.__shifts = [];
            window.__missing = 0;
            try {
                new PerformanceObserver((list) => {
                    for (const entry of list.getEntries())
                        for (const source of entry.sources) window.__shifts.push(String(source.node?.className ?? source.node?.nodeName));
                }).observe({ type: "layout-shift", buffered: true });
            } catch { /* 沒有 layout-shift 的瀏覽器：只剩幾何與屬性的檢查 */ }
            const tick = () => {
                // 側欄已經在畫面上、而 <html> 缺 data-js：就是畫出了導覽鈕消失的那一格。
                if (document.querySelector(".ep-side") && !document.documentElement.hasAttribute("data-js")) window.__missing++;
                requestAnimationFrame(tick);
            };
            requestAnimationFrame(tick);
        });

        const geometry = () => page.evaluate(() => {
            const box = (selector) => {
                const r = document.querySelector(selector)?.getBoundingClientRect();
                return r ? [r.x, r.y, r.width, r.height].map(Math.round) : null;
            };
            return {
                top: box(".ep-shell-top"),
                side: box(".ep-side"),
                foot: box(".ep-side-foot"),
                js: document.documentElement.hasAttribute("data-js"),
                collapsed: document.documentElement.dataset.side ?? "",
            };
        });
        const sameShell = (expected, actual, where) => {
            if (!actual.js) throw new Error(`${where}：<html> 沒有 data-js`);
            if (actual.collapsed !== expected.collapsed) throw new Error(`${where}：收合狀態變了 ${JSON.stringify(expected.collapsed)} → ${JSON.stringify(actual.collapsed)}`);
            if (JSON.stringify(actual.top) !== JSON.stringify(expected.top)) throw new Error(`${where}：頂欄 ${JSON.stringify(expected.top)} → ${JSON.stringify(actual.top)}`);
            if (JSON.stringify(actual.side) !== JSON.stringify(expected.side)) throw new Error(`${where}：側欄 ${JSON.stringify(expected.side)} → ${JSON.stringify(actual.side)}`);
            if (JSON.stringify(actual.foot) !== JSON.stringify(expected.foot)) throw new Error(`${where}：左下角帳號列 ${JSON.stringify(expected.foot)} → ${JSON.stringify(actual.foot)}`);
        };
        // 換到 path 後等頁面穩定（動畫收尾、串流結束），再比對外殼，並檢查沒有缺屬性的畫面與外殼元素的版面位移。
        // 業務模塊與對話紀錄在側欄；成員、帳號這類系統設定收在帳號選單（popover），要先打開才點得到。
        const visit = async (name, path, expected) => {
            const sideLink = page.locator(`a[href='${path}']:is(.ep-side-link, .ep-side-new-chat, .ep-history-filter)`);
            if ((await sideLink.count()) > 0) {
                await sideLink.click();
            } else {
                const menu = page.locator("#ep-account-menu");
                if (!(await menu.evaluate((el) => el.matches(":popover-open")))) await page.click(".ep-portal-user");
                await menu.locator(`a.ep-menu-item[href='${path}']`).click();
            }
            await until(`應換到 ${path}`, async () => new URL(page.url()).pathname === path);
            await page.evaluate(() => document.getElementById("ep-account-menu")?.hidePopover?.());
            await page.waitForTimeout(600);
            sameShell(expected, await geometry(), name);
            const { shifts, missing } = await page.evaluate(() => ({ shifts: window.__shifts, missing: window.__missing }));
            if (missing > 0) throw new Error(`${name}：有 ${missing} 格畫面缺 data-js`);
            const shell = shifts.filter((c) => /ep-shell-top|ep-side|ep-brand|ep-console-body/.test(c));
            if (shell.length > 0) throw new Error(`${name}：外殼元素有版面位移 ${JSON.stringify(shell)}`);
            await page.evaluate(() => { window.__shifts = []; window.__missing = 0; });
        };

        const home = `/portal/${tenant}`;
        let expanded;
        await step("登入後在互動的工作區：記下外殼的位置", async () => {
            await signIn();
            await page.waitForTimeout(600);
            expanded = await geometry();
            if (!expanded.js) throw new Error("工作區的 <html> 沒有 data-js");
            if (expanded.side?.[0] !== 0 || expanded.side?.[1] !== 0) throw new Error(`側欄沒有從視窗左上角展開：${JSON.stringify(expanded.side)}`);
            if (expanded.top?.[0] !== expanded.side?.[2] || expanded.top?.[1] !== 0) throw new Error(`頂欄沒有接在側欄右側頂端：${JSON.stringify(expanded)}`);
            if (!expanded.foot || expanded.foot[1] < expanded.side[3] / 2) throw new Error(`帳號資料沒有位於左下角：${JSON.stringify(expanded)}`);
            const openUserMenu = await page.evaluate(async () => {
                document.querySelector(".ep-portal-user")?.click();
                const menu = document.getElementById("ep-account-menu");
                const open = menu?.matches(":popover-open") === true;
                const rect = menu?.getBoundingClientRect();
                menu?.hidePopover?.();
                return { open, left: rect?.x ?? -1, bottom: rect?.bottom ?? -1 };
            });
            if (!openUserMenu.open || openUserMenu.left > expanded.side[2]) throw new Error(`左下角帳號選單沒有從左下角展開：${JSON.stringify(openUserMenu)}`);
            await page.evaluate(() => { window.__shifts = []; window.__missing = 0; });
        });
        await step("工作區 → 成員 → 帳號 → 對話紀錄 → 工作區：外殼不動", async () => {
            await visit("成員", `${home}/members`, expanded);
            await visit("帳號", `${home}/account`, expanded);
            await visit("對話紀錄", `${home}/history`, expanded);
            await visit("工作區", home, expanded);
        });

        let collapsed;
        await step("收合側欄再來回換頁：仍是窄欄，位置不動", async () => {
            await page.click(".ep-side-toggle");
            await until("側欄應收成窄欄", async () => (await page.evaluate(() => document.documentElement.dataset.side)) === "collapsed");
            await page.waitForTimeout(600);
            collapsed = await geometry();
            if (collapsed.side[2] >= expanded.side[2]) throw new Error(`收合後側欄沒有變窄：${expanded.side[2]} → ${collapsed.side[2]}`);
            await page.evaluate(() => { window.__shifts = []; window.__missing = 0; });
            await visit("成員（收合）", `${home}/members`, collapsed);
            await visit("帳號（收合）", `${home}/account`, collapsed);
            await visit("工作區（收合）", home, collapsed);
        });
        await step("重新整理：偏好還在，第一格就是窄欄", async () => {
            await page.reload();
            await circuitConnected();
            await page.waitForTimeout(600);
            sameShell(collapsed, await geometry(), "重新整理");
        });
    },

    // 首頁的輸入區：一開就聚焦、沒有日期欄與長段說明；多行輸入自動長高；Enter 送出，Shift+Enter 換行，
    // 輸入法組字中的 Enter 與空白都不送出；範例點了就送出；說明收在原生 popover（可開、可用 Esc 關）。
    async composer() {
        const area = page.locator("textarea#query");
        const send = page.locator("button.ep-send");
        const home = `${base}/portal/${tenant}`;

        await step("首頁：輸入框已聚焦、沒有日期欄與長段說明、空白時送出鈕停用", async () => {
            await signIn();
            await until("輸入框應已聚焦", async () => (await page.evaluate(() => document.activeElement?.id)) === "query");
            if ((await page.locator("input[type=date]").count()) !== 0) throw new Error("首頁還有日期欄");
            const text = await page.locator(".ep-ask").innerText();
            if (text.includes("哪一天有效") || text.includes("不填日期")) throw new Error(`首頁還有日期的說明：${text}`);
            if (text.includes("想查哪一條法規")) throw new Error(`首頁把用途框死成只能查法規：${text}`);
            if (!(await send.isDisabled())) throw new Error("空白時送出鈕應停用");
            if ((await page.locator(".ep-examples .ep-chip").count()) < 1) throw new Error("沒有範例");
        });
        await step("Shift+Enter 換行、輸入框跟著長高、不送出、送出鈕啟用", async () => {
            const before = (await area.boundingBox()).height;
            for (const line of ["噪音", "管制", "標準", "法條"]) {
                await page.keyboard.type(line);
                await page.keyboard.press("Shift+Enter");
            }
            await page.keyboard.type("整理");
            let seen = "";
            try {
                await until("輸入框應含換行", async () => {
                    seen = await area.inputValue();
                    return seen.includes("\n");
                });
            } catch (error) {
                throw new Error(`${error.message} value=${JSON.stringify(seen)}`, { cause: error });
            }
            // 長高是輸入事件之後才發生的（forms.js），文字出現的當下還沒量得到：輪詢，不是量一次。
            await until(`輸入框應跟著長高（原本 ${before}）`, async () => {
                const height = (await area.boundingBox()).height;
                return height > before || height;
            });
            await until("有字之後送出鈕應啟用", async () => await send.isEnabled());
            await page.waitForTimeout(300);
            if ((await turns().count()) !== 0) throw new Error("Shift+Enter 不該送出");
        });
        await step("輸入法組字中的 Enter 不送出", async () => {
            const prevented = await area.evaluate((element) => {
                const event = new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true, cancelable: true });
                element.dispatchEvent(event);
                return event.defaultPrevented;
            });
            if (prevented) throw new Error("組字中的 Enter 被攔下了（會吃掉選字）");
            await page.waitForTimeout(300);
            if ((await turns().count()) !== 0) throw new Error("組字中的 Enter 不該送出");
        });
        await step("空白按 Enter 不送出", async () => {
            await area.fill("   ");
            await page.keyboard.press("Enter");
            await page.waitForTimeout(300);
            if ((await turns().count()) !== 0) throw new Error("空白不該送出");
        });
        await step("Enter 送出：得到回答、輸入框清空", async () => {
            await area.fill(question);
            await page.keyboard.press("Enter");
            await answered(1);
            await until("輸入框應清空", async () => (await area.inputValue()) === "");
        });
        await step("新對話的範例：點了就送出", async () => {
            await page.goto(home);
            await circuitConnected();
            await page.locator(".ep-examples .ep-chip").first().click();
            await answered(1);
        });
        await step("說明收在原生 popover：點開看得到資料送出的揭露，Esc 關閉", async () => {
            await page.goto(home);
            await circuitConnected();
            await page.click("button[popovertarget=ask-info]");
            const open = () => page.evaluate(() => document.getElementById("ask-info")?.matches(":popover-open") === true);
            await until("說明面板應開啟", open);
            const text = await page.locator("#ask-info").innerText();
            if (!text.includes("用條文裡會出現的詞") || !text.includes("模型服務")) throw new Error(`說明缺內容：${text}`);
            await page.keyboard.press("Escape");
            await until("Esc 後說明面板應關閉", async () => !(await open()));
        });
    },

    // 在 circuit 裡從自己的租戶切到別人的租戶（不是新的頁面請求）：入口的授權擋下，看不到對方的內容。
    async "cross-tenant"() {
        const other = env("E2E_OTHER_TENANT");
        await step("登入", signIn);
        await step("切到別的租戶：被擋下，沒有工作區，也看不到後台的外殼", async () => {
            await page.evaluate((target) => window.Blazor.navigateTo(`/portal/${target}`), other);
            await until("應顯示不能開啟", async () => (await page.locator("body").innerText()).includes("你目前不能開啟這個頁面"));
            if ((await page.locator("#query").count()) !== 0) throw new Error("別人的租戶仍出現了輸入框");
            const text = await page.locator("body").innerText();
            if (text.includes("稽核紀錄") || (await page.locator("a.ep-side-link[href='/ui']").count()) !== 0) throw new Error(`客戶看到了後台的外殼：${text}`);
        });
        await step("可以回到自己的組織", async () => {
            await page.click("a.ep-btn-primary");
            await until("應回到自己的工作區", async () => (await page.locator("#query").count()) === 1);
        });
    },

    // 首次進入工作區與冷載入既定對話：SSR 預先渲染到 SignalR 接手之間，不閃出「載入中…」，
    // 主內容區塊不消失重來，ep-rise 進場也不在 bl-root 抽換時歸零重跑。
    async "first-load"() {
        await page.addInitScript(() => {
            window.__firstLoadFrames = [];
            const record = () => {
                const hero = document.querySelector(".ep-ask-hero");
                const turn = document.querySelector(".ep-turn");
                const status = document.querySelector(".ep-ask .ep-status");
                const main = document.querySelector(".ep-ask");
                window.__firstLoadFrames.push({
                    hasHero: Boolean(hero),
                    heroY: hero ? Math.round(hero.getBoundingClientRect().y) : null,
                    hasTurn: Boolean(turn),
                    turnY: turn ? Math.round(turn.getBoundingClientRect().y) : null,
                    status: status ? status.textContent : null,
                    askOpacity: main ? parseFloat(getComputedStyle(main).opacity) : null,
                });
                requestAnimationFrame(record);
            };
            requestAnimationFrame(record);
        });

        const assertSmoothFrames = async (label, expectTurn) => {
            await page.waitForTimeout(500);
            const frames = await page.evaluate(() => window.__firstLoadFrames);
            if (frames.length < 5) throw new Error(`${label}：擷取的影格太少（${frames.length}）`);
            const loading = frames.find((f) => f.status !== null);
            if (loading) throw new Error(`${label}：出現「${loading.status}」閃爍`);
            const key = expectTurn ? "hasTurn" : "hasHero";
            const yKey = expectTurn ? "turnY" : "heroY";
            const firstSeen = frames.findIndex((f) => f[key]);
            if (firstSeen === -1) throw new Error(`${label}：找不到預期內容（${key}）`);
            let maxY = frames[firstSeen][yKey];
            let minY = frames[firstSeen][yKey];
            for (let i = firstSeen; i < frames.length; i++) {
                const frame = frames[i];
                if (!frame[key]) throw new Error(`${label}：第 ${i} 格內容消失又重繪`);
                const y = frame[yKey];
                if (y > minY) throw new Error(`${label}：第 ${i} 格垂直位置倒退（${minY} → ${y}），進場動畫重跑`);
                minY = Math.min(minY, y);
                maxY = Math.max(maxY, y);
            }
            if (maxY < minY) throw new Error(`${label}：座標異常`);
        };

        await step("登入後首次進入工作區：不閃載入中、不掉內容、動畫不重跑", async () => {
            await signIn();
            await assertSmoothFrames("登入後首次進入", false);
        });

        let conversationUrl;
        await step("提出一題建立既有對話", async () => {
            await submit(question);
            await answered(1);
            await until("網址應換成對話 Id", async () => /\/c\/[0-9a-f-]+$/i.test(page.url()));
            conversationUrl = page.url();
        });

        await step("冷載入既有對話（/c/{id}）：SSR 到互動接手不閃載入中與空白", async () => {
            await page.goto(conversationUrl);
            await circuitConnected();
            await assertSmoothFrames("冷載入既有對話", true);
        });

        await step("有歷史紀錄時冷載入首頁：不閃載入中、動畫不重跑", async () => {
            await page.goto(`${base}/portal/${tenant}`);
            await circuitConnected();
            await assertSmoothFrames("冷載入首頁", false);
        });

        // Blazor 接手不是一批做完：外殼先換（bl-root 抽換、舊區塊移除），頁面內容晚幾毫秒（等授權查詢）才長出來。
        // 用真的頁面與真的 forms.js、platform.css 模擬這兩批：動畫已播完時（接手比進場慢），晚到的區塊不能從 opacity 0 再播一次。
        await step("接手分兩批渲染：晚到的區塊接續進場，不從頭播", async () => {
            await page.goto(`${base}/ui/login`);
            await page.waitForTimeout(900);
            const opacities = await page.evaluate(async () => {
                const body = document.querySelector(".ep-auth-body");
                const blocks = [...body.children];
                const marker = document.body.appendChild(document.createComment("/bl-root"));
                await Promise.resolve();
                marker.remove();
                blocks.forEach((block) => block.remove());
                await new Promise((resolve) => setTimeout(resolve, 5));
                const fresh = blocks.map((block) => body.appendChild(block.cloneNode(true)));
                await new Promise((resolve) => requestAnimationFrame(resolve));
                return fresh.map((block) => Number(getComputedStyle(block).opacity));
            });
            if (opacities.length === 0 || opacities.some((opacity) => opacity < 1)) {
                throw new Error(`晚到的區塊的進場動畫從頭重播了（opacity ${JSON.stringify(opacities)}）`);
            }
        });

        // 進場動畫從首次繪製就開始，forms.js 常常晚一點才執行（前面還有要下載與執行的腳本）。接續的起點若取腳本執行的時刻，
        // 接手時動畫會被往回倒一段。把 forms.js 壓晚，在腳本執行後模擬接手，區塊的可見度不得倒退。
        // startTimeHeld：瀏覽器要等合成器回報才填得出 startTime，主執行緒忙的時候腳本執行當下還是 null。回報的時機
        // 控制不了，所以在頁面裡扣住 startTime 與 ready，等腳本跑完才放行。
        const handoverAfterLateScript = async ({ delayMs, startTimeHeld }) => {
            const late = await page.context().newPage();
            await late.route(/design\/forms[^/]*\.js(\?.*)?$/, async (route) => {
                await new Promise((resolve) => setTimeout(resolve, delayMs));
                await route.continue();
            });
            if (startTimeHeld) {
                await late.addInitScript(() => {
                    const startTime = Object.getOwnPropertyDescriptor(Animation.prototype, "startTime");
                    const ready = Object.getOwnPropertyDescriptor(Animation.prototype, "ready");
                    let held = true;
                    const released = new Promise((resolve) => {
                        window.__release = () => {
                            held = false;
                            resolve();
                        };
                    });
                    Object.defineProperty(Animation.prototype, "startTime", {
                        configurable: true,
                        get() { return held ? null : startTime.get.call(this); },
                        set(value) { startTime.set.call(this, value); },
                    });
                    Object.defineProperty(Animation.prototype, "ready", {
                        configurable: true,
                        get() { return released.then(() => ready.get.call(this)); },
                    });
                });
            }
            await late.addInitScript(() => {
                window.__rise = [];
                const tick = () => {
                    const blocks = [...document.querySelectorAll(".ep-auth-body > *")];
                    // 模擬的兩批之間有一格沒有區塊（那是接手時內容區空一格的問題，不在這裡量）：沒有區塊的格不算。
                    if (blocks.length > 0) {
                        window.__rise.push(blocks.reduce((sum, block) => sum + Number(getComputedStyle(block).opacity), 0));
                    }
                    requestAnimationFrame(tick);
                };
                requestAnimationFrame(tick);
            });
            try {
                // forms.js 在 body 尾端、會擋住剖析：DOMContentLoaded 到了就代表它執行過了，不靠固定的等待時間。
                await late.goto(`${base}/ui/login`, { waitUntil: "domcontentloaded" });
                await late.evaluate(async () => {
                    window.__release?.();
                    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
                    const body = document.querySelector(".ep-auth-body");
                    const blocks = [...body.children];
                    const marker = document.body.appendChild(document.createComment("/bl-root"));
                    await Promise.resolve();
                    marker.remove();
                    blocks.forEach((block) => block.remove());
                    await new Promise((resolve) => setTimeout(resolve, 5));
                    blocks.forEach((block) => body.appendChild(block.cloneNode(true)));
                });
                await late.waitForTimeout(700);
                const samples = await late.evaluate(() => window.__rise);
                const drop = samples.findIndex((value, i) => i > 0 && samples[i - 1] > 0.05 && value < samples[i - 1] - 0.05);
                if (drop !== -1) {
                    throw new Error(`接手時進場動畫倒退了（第 ${drop} 格 ${samples[drop - 1].toFixed(2)} → ${samples[drop].toFixed(2)}）`);
                }
            } finally {
                await late.close();
            }
        };
        await step("接手發生在進場中途：接續不往回倒", async () => {
            await handoverAfterLateScript({ delayMs: 250, startTimeHeld: false });
        });
        await step("腳本執行時 startTime 還沒回報：接續仍不往回倒", async () => {
            await handoverAfterLateScript({ delayMs: 250, startTimeHeld: true });
        });
        await step("腳本晚到進場已播完：接手不重播", async () => {
            await handoverAfterLateScript({ delayMs: 1200, startTimeHeld: false });
        });
    },

    // 授權知識圖譜進頁面時，第一個看得到的畫面就是最後的視角：圖一建好是縮放 1 的實際大小，若直接露出來，
    // 使用者會先看到放大的卡片、隨後才縮到適合視窗。每個 frame 記下畫布的可見度與縮放，可見之後縮放不得再變。
    async "law-graph-viewport"() {
        await step("登入後前往法規體系與合規：圖譜可見之後縮放不再變", async () => {
            await signIn();
            await page.addInitScript(() => {
                window.__graphFrames = [];
                const tick = () => {
                    const canvas = document.querySelector(".ep-graph-canvas");
                    const graph = canvas?._g6Instance;
                    if (canvas && graph) {
                        window.__graphFrames.push({
                            opacity: Number(getComputedStyle(canvas).opacity),
                            zoom: Number(graph.getZoom().toFixed(3)),
                            state: canvas.dataset.graphState ?? "",
                        });
                    }
                    requestAnimationFrame(tick);
                };
                requestAnimationFrame(tick);
            });
            await page.goto(`${base}/portal/${tenant}/laws`);
            await until("圖譜應建好", async () => (await page.evaluate(() => window.__graphFrames.length)) > 0);
            await page.waitForTimeout(2000); // 建圖、定視角、淡入都要時間；等它們都做完再比對

            const frames = await page.evaluate(() => window.__graphFrames);
            const visible = frames.filter((frame) => frame.opacity > 0);
            if (visible.length === 0) throw new Error(`圖譜一直沒有顯示：${JSON.stringify(frames.slice(-3))}`);
            const changed = visible.filter((frame) => Math.abs(frame.zoom - visible[0].zoom) > 0.001);
            if (changed.length > 0) {
                throw new Error(`圖譜顯示之後縮放又變了（${visible[0].zoom} → ${changed[0].zoom}），使用者會看到先放大再縮小：${JSON.stringify(visible.slice(0, 4))}`);
            }
            if (!frames.some((frame) => frame.state === "ready" && frame.opacity > 0)) throw new Error("圖譜沒有走到 ready 並顯示");
        });
    },

    // 授權知識圖譜的檢視面板：浮在畫布上、不占版面（開關不改變畫布寬度，圖才不會重新適應而跳動）；
    // 預設收起，點節點打開並把被選的節點讓到面板左邊；Esc、✕、「節點詳情」都能收起，焦點不掉到 body。
    async "law-graph-inspector"() {
        const state = () => page.evaluate(() => {
            const canvas = document.querySelector(".ep-graph-canvas");
            const host = document.querySelector(".ep-graph-host");
            const sheet = document.querySelector(".ep-graph-inspector");
            const rect = sheet.getBoundingClientRect();
            return {
                canvasW: canvas.clientWidth,
                open: host.dataset.inspectorOpen,
                visibility: getComputedStyle(sheet).visibility,
                position: getComputedStyle(sheet).position,
                left: Math.round(rect.left),
                right: Math.round(rect.right),
                expanded: document.querySelector("[data-inspector-open-btn]").getAttribute("aria-expanded"),
                title: document.querySelector(".ep-inspector-title")?.textContent ?? "",
                focus: document.activeElement?.id || document.activeElement?.className?.toString() || document.activeElement?.tagName,
            };
        });
        // 以標題找節點，回傳它在畫面上的中心與右緣（卡片寬 284、乘上縮放）。
        const nodeScreen = (title) => page.evaluate((wanted) => {
            const canvas = document.querySelector(".ep-graph-canvas");
            const graph = canvas._g6Instance;
            const found = graph.getNodeData().find((n) => n.data?.raw?.title === wanted);
            if (!found) return null;
            const box = canvas.getBoundingClientRect();
            const [x, y] = graph.getViewportByCanvas(graph.getElementPosition(found.id));
            return { x: box.left + x, y: box.top + y, right: box.left + x + 142 * graph.getZoom() };
        }, title);

        await step("登入後前往法規體系與合規：面板預設收起，不占畫布寬度", async () => {
            await signIn();
            // 側面板要容器寬度達 68rem（扣掉側欄約需 1600px 的視窗）；更窄是從底部升起的面板，在最後一步驗。
            await page.setViewportSize({ width: 1700, height: 900 });
            await page.goto(`${base}/portal/${tenant}/laws`);
            await until("圖譜應建好", async () => (await page.evaluate(() => Boolean(document.querySelector(".ep-graph-canvas")?._g6Instance))) === true);
            await page.waitForTimeout(1500);
            const s = await state();
            if (s.open !== "false" || s.visibility !== "hidden" || s.expanded !== "false") throw new Error(`面板應預設收起：${JSON.stringify(s)}`);
        });

        let closed;
        await step("點節點：面板打開、畫布寬度不變、節點讓到面板左邊", async () => {
            await page.evaluate(() => document.querySelector(".ep-graph-canvas-wrap").scrollIntoView({ block: "center" }));
            await page.waitForTimeout(300);
            closed = await state();
            const target = await nodeScreen("空氣污染防制法施行細則");
            if (!target) throw new Error("圖上找不到「空氣污染防制法施行細則」");
            await page.mouse.click(target.x, target.y);
            await until("面板應打開", async () => (await state()).open === "true");
            await page.waitForTimeout(500);
            const opened = await state();
            if (opened.visibility !== "visible" || opened.expanded !== "true") throw new Error(`面板沒有顯示：${JSON.stringify(opened)}`);
            if (opened.canvasW !== closed.canvasW) throw new Error(`面板不該改變畫布寬度：${closed.canvasW} → ${opened.canvasW}`);
            if (opened.title !== "空氣污染防制法施行細則") throw new Error(`面板應顯示被選的法規：${opened.title}`);
            const after = await nodeScreen("空氣污染防制法施行細則");
            if (after.right > opened.left) throw new Error(`被選的節點被面板蓋住：節點右緣 ${Math.round(after.right)} > 面板左緣 ${opened.left}`);
            if (shots) await page.locator(".ep-graph-canvas-wrap").screenshot({ path: `${shots}/law-inspector-open.png` });
        });

        await step("關係清單：點母法在圖上選取它，面板換成它的資料", async () => {
            const link = page.locator(".ep-inspector-rel-link").first();
            const wanted = (await link.textContent())?.trim();
            if (!wanted) throw new Error("面板沒有關係清單");
            await link.click();
            await until(`面板應換成「${wanted}」`, async () => (await state()).title === wanted);
            if ((await state()).canvasW !== closed.canvasW) throw new Error("換選節點不該改變畫布寬度");
        });

        await step("Esc 收起；「節點詳情」開關；✕ 收起並把焦點還給「節點詳情」", async () => {
            await page.keyboard.press("Escape");
            await until("Esc 應收起面板", async () => (await state()).open === "false");
            await page.waitForTimeout(400);
            const afterEsc = await state();
            if (afterEsc.visibility !== "hidden" || afterEsc.canvasW !== closed.canvasW) throw new Error(`Esc 之後：${JSON.stringify(afterEsc)}`);

            await page.click("[data-inspector-open-btn]");
            await until("按鈕應打開面板", async () => (await state()).open === "true");
            if ((await state()).focus !== "ep-graph-inspector") throw new Error(`打開後焦點應在面板：${(await state()).focus}`);

            await page.click("[data-inspector-close]");
            await until("✕ 應收起面板", async () => (await state()).open === "false");
            const afterClose = await state();
            if (!String(afterClose.focus).includes("ep-inspector-reopen")) throw new Error(`收起後焦點應回到「節點詳情」：${afterClose.focus}`);
            if (afterClose.canvasW !== closed.canvasW) throw new Error("✕ 不該改變畫布寬度");
        });

        await step("窄視窗：面板改為從底部升起", async () => {
            await page.setViewportSize({ width: 800, height: 900 });
            await page.waitForTimeout(500);
            await page.click("[data-inspector-open-btn]");
            await until("窄視窗按鈕應打開面板", async () => (await state()).open === "true");
            await page.waitForTimeout(400);
            const narrow = await state();
            if (narrow.position !== "fixed" || narrow.visibility !== "visible") throw new Error(`窄視窗應為底部面板：${JSON.stringify(narrow)}`);
            if (shots) await page.screenshot({ path: `${shots}/law-inspector-narrow.png` });
        });
    },

    // 授權知識圖譜的圖例與層級切換：層級是可複選的顯示／隱藏開關（不是單選的打亮）、至少留一層、鍵盤切換焦點不掉、
    // 連線樣式有文字說明；「違憲失效」是另一種標記，只打亮相關節點、不改畫的內容。
    async "law-graph-legend"() {
        const legend = () => page.evaluate(() => {
            const canvas = document.querySelector(".ep-graph-canvas");
            const graph = canvas._g6Instance;
            const bar = document.querySelector(".ep-graph-swimlanes");
            const tiers = [...bar.querySelectorAll(".ep-swimlane-pill[data-tier]")].map((b) => ({ tier: b.dataset.graphFilterTier, shown: b.getAttribute("aria-pressed") === "true" }));
            const invalid = bar.querySelector("[data-graph-filter-tier='invalid']");
            return {
                state: canvas.dataset.graphState,
                nodes: graph.getNodeData().filter((n) => n.data?.raw).length, // 法規節點；不含「+N 部」的展開膠囊
                tiers,
                reset: Boolean(bar.querySelector("[data-graph-legend-reset]")),
                invalidText: invalid?.textContent ?? "",
                invalidOn: invalid?.getAttribute("aria-pressed") === "true",
                edges: [...bar.querySelectorAll(".ep-legend-edge")].map((li) => `${li.dataset.kind}:${li.textContent.trim()}:${li.querySelector("line")?.getAttribute("stroke-dasharray") ? "dashed" : "solid"}`),
                status: bar.querySelector("[data-legend-status]")?.textContent ?? "",
                focus: document.activeElement?.dataset?.graphFilterTier ?? (document.activeElement?.hasAttribute?.("data-graph-legend-reset") ? "reset" : null),
                dimmed: graph.getNodeData().filter((n) => (graph.getElementState(n.id) || []).includes("inactive")).length,
            };
        });
        const tierChip = (tier) => page.locator(`.ep-swimlane-pill[data-graph-filter-tier='${tier}']`);
        const settled = (what, probe) => until(what, async () => {
            const s = await legend();
            return s.state === "ready" && probe(s);
        });

        await step("登入後前往法規體系與合規：三個層級都顯示、連線樣式有文字說明", async () => {
            await signIn();
            await page.setViewportSize({ width: 1700, height: 900 });
            await page.goto(`${base}/portal/${tenant}/laws`);
            await settled("圖譜應建好並顯示", (s) => s.nodes >= 3);
            const s = await legend();
            if (JSON.stringify(s.tiers.map((t) => t.shown)) !== "[true,true,true]") throw new Error(`三個層級應都顯示：${JSON.stringify(s.tiers)}`);
            if (s.reset) throw new Error("沒有隱藏任何層級時不該有「全部顯示」");
            if (!s.invalidText.includes("違憲失效")) throw new Error(`違憲失效的標記要有文字，不能只有符號：${JSON.stringify(s.invalidText)}`);
            if (s.edges.length !== 2 || !s.edges.some((e) => e.startsWith("direct:") && e.endsWith(":solid")) || !s.edges.some((e) => e.startsWith("sub:") && e.endsWith(":dashed"))) {
                throw new Error(`連線圖例應有實線的直接授權與虛線的再授權：${JSON.stringify(s.edges)}`);
            }
            if (shots) await page.locator(".ep-graph-canvas-wrap").screenshot({ path: `${shots}/law-legend-all.png` });
        });

        await step("隱藏 Tier 3：該層從圖上消失、其餘照舊，焦點留在原來的開關", async () => {
            await tierChip(3).focus();
            await page.keyboard.press("Enter");
            await settled("Tier 3 應被隱藏", (s) => s.nodes === 2 && s.tiers.find((t) => t.tier === "3")?.shown === false);
            const s = await legend();
            if (!s.reset) throw new Error("隱藏層級後應出現「全部顯示」");
            if (s.focus !== "3") throw new Error(`切換後焦點應留在 Tier 3 的開關：${s.focus}`);
            if (shots) await page.locator(".ep-graph-canvas-wrap").screenshot({ path: `${shots}/law-legend-hidden.png` });
        });

        await step("至少留一個層級：最後一層關不掉，並說明原因", async () => {
            await tierChip(2).click();
            await settled("Tier 2 也被隱藏", (s) => s.nodes === 1);
            await tierChip(1).click();
            await until("應說明至少要留一層", async () => (await legend()).status.includes("至少"));
            const s = await legend();
            if (s.nodes !== 1 || s.tiers.find((t) => t.tier === "1")?.shown !== true) throw new Error(`最後一層不該被關掉：${JSON.stringify(s)}`);
        });

        await step("全部顯示：回到三層，「全部顯示」消失", async () => {
            await page.locator("[data-graph-legend-reset]").click();
            await settled("應回到三層", (s) => s.nodes === 3 && !s.reset && s.tiers.every((t) => t.shown));
        });

        await step("違憲失效是標記：只打亮相關節點，不改變畫的內容", async () => {
            await tierChip("invalid").click();
            await until("應打亮違憲失效的節點", async () => {
                const s = await legend();
                return s.invalidOn && s.dimmed > 0;
            });
            if ((await legend()).nodes !== 3) throw new Error("打亮不該增減節點");
            await tierChip("invalid").click();
            await until("再按一次應取消", async () => {
                const s = await legend();
                return !s.invalidOn && s.dimmed === 0;
            });
        });
    },

    // 授權知識圖譜的分層揭露：領域圖節點多時先只畫法律層，每部法律旁一顆「授權 N 部子法規」膠囊，點了才展開下一層；
    // 搜尋被收起的法規會自己展開路徑；「怎麼讀這張圖」常駐、關掉後記住；排版與全螢幕收在「檢視選項」。
    // 測試用的假 canon 只有三個節點（不分層），所以載入前把圖譜資料換成合成的 14 部法律。
    async "law-graph-disclosure"() {
        await page.addInitScript(() => {
            document.addEventListener("DOMContentLoaded", () => {
                const el = document.querySelector("[data-canon-graph]");
                if (!el) return;
                const payload = JSON.parse(el.dataset.canonGraph);
                const node = (id, title, tier, documentType = "") => ({
                    id, jurisdiction: "TW-CENTRAL", idScheme: "synthetic", localId: id, title, uri: "", normKind: "", documentType,
                    dateDocument: "", hierarchyTier: tier, totalChildren: 0, truncatedChildren: 0, articleCount: 1,
                    invalidationCount: 0, guidanceCount: 0, focus: false, focusHref: null, structureHref: null, expandHref: null,
                });
                const nodes = [];
                const edges = [];
                for (let i = 0; i < 14; i += 1) {
                    nodes.push(node(`L${i}`, `合成法律 ${i}`, 1));
                    // 法律 0：兩部「辦法」成組、一部「施行細則」單件；法律 5：兩種各一部（併進「其他」組）；其餘一部。
                    const kids = i === 0 ? [["a", "辦法"], ["b", "辦法"], ["c", "施行細則"]] : i === 5 ? [["a", "辦法"], ["b", "標準"]] : [["a", "辦法"]];
                    kids.forEach(([key, type]) => {
                        nodes.push(node(`C${i}${key}`, `合成命令 ${i}${key}`, 2, type));
                        edges.push({ source: `L${i}`, target: `C${i}${key}`, kind: "delegation", anchorArticles: [], allRooted: false });
                    });
                }
                // 法律 7 底下的命令被宣告違憲失效：它一開始收在膠囊後面，用來驗「看哪些命令被宣告違憲失效」會先把它露出來。
                nodes.find((n) => n.id === "C7a").invalidationCount = 1;
                payload.nodes = nodes;
                payload.edges = edges;
                el.dataset.canonGraph = JSON.stringify(payload);
            });
        });

        const graphState = () => page.evaluate(() => {
            const canvas = document.querySelector(".ep-graph-canvas");
            const graph = canvas?._g6Instance;
            if (!graph) return null;
            const all = graph.getNodeData();
            const capsules = all.filter((n) => n.data?.isGroupCapsule === "yes");
            return {
                state: canvas.dataset.graphState,
                // 展開／收合重排期間節點還在換位置（data-graph-busy）；這時點下去會點到空白處。
                busy: canvas.hasAttribute("data-graph-busy"),
                laws: all.filter((n) => n.data?.raw?.hierarchyTier === 1).length,
                commands: all.filter((n) => (n.data?.raw?.hierarchyTier ?? 0) >= 2).length,
                capsules: capsules.map((n) => n.id),
                labels: Object.fromEntries(capsules.map((n) => [n.id, n.data.cardLabel])),
                selected: all.filter((n) => (graph.getElementState(n.id) || []).includes("selected")).map((n) => n.id),
                shown: all.filter((n) => n.data?.raw).map((n) => n.id),
                dimmed: all.filter((n) => (graph.getElementState(n.id) || []).includes("inactive")).length,
            };
        });
        const settled = async (what, probe) => {
            let last;
            try {
                await until(what, async () => {
                    last = await graphState();
                    return last?.state === "ready" && !last.busy && probe(last);
                });
            } catch (error) {
                throw new Error(`${error.message}；圖的狀態：${JSON.stringify(last)}`);
            }
        };
        // 把節點帶進視野再用真的滑鼠點它：圖很大時有些節點一開始在畫布外。
        const clickNode = async (id) => {
            await settled(`點 ${id} 之前圖應停止重排`, () => true);
            await page.evaluate(() => document.querySelector(".ep-graph-canvas-wrap").scrollIntoView({ block: "center" }));
            const at = await page.evaluate(async (wanted) => {
                const canvas = document.querySelector(".ep-graph-canvas");
                const graph = canvas._g6Instance;
                if (!graph.hasNode(wanted)) return null;
                await graph.focusElement(wanted, false);
                const box = canvas.getBoundingClientRect();
                const [x, y] = graph.getViewportByCanvas(graph.getElementPosition(wanted));
                return { x: box.left + x, y: box.top + y };
            }, id);
            if (!at) throw new Error(`圖上找不到 ${id}`);
            await page.mouse.click(at.x, at.y);
        };

        await step("載入 14 部法律：只畫法律層、每部旁一顆膠囊，說明常駐、進階控制收起來", async () => {
            await signIn();
            await page.setViewportSize({ width: 1700, height: 900 });
            await page.goto(`${base}/portal/${tenant}/laws`);
            await settled("圖譜應建好並顯示", (s) => s.laws > 0);
            const s = await graphState();
            if (s.laws !== 14 || s.commands !== 0) throw new Error(`首屏應只有 14 部法律：${JSON.stringify(s)}`);
            if (s.capsules.length !== 14 || !s.capsules.every((id) => id.startsWith("dsc__"))) throw new Error(`每部法律旁應有一顆膠囊：${JSON.stringify(s.capsules)}`);
            if (!s.labels.dsc__L0.includes("授權 3 部子法規") || !s.labels.dsc__L0.includes("點擊展開")) throw new Error(`膠囊要寫數量與動作：${s.labels.dsc__L0}`);
            if (!(await page.locator("[data-graph-guide]").isVisible())) throw new Error("「怎麼讀這張圖」第一次看到時應該在畫布上方");
            if ((await page.locator("[data-graph-guide-toggle]").getAttribute("aria-expanded")) !== "true") throw new Error("說明開著時「怎麼讀」應是展開狀態");
            if (await page.locator(".ep-graph-options-panel").isVisible()) throw new Error("「檢視選項」預設應收起");
            if (await page.locator("[data-graph-action='layout-stufenbau']").isVisible()) throw new Error("排版切換應收在「檢視選項」裡，首屏看不到");
            if (shots) await page.locator(".ep-graph-stage").screenshot({ path: `${shots}/law-disclosure-first.png` });
        });

        await step("點法律 0 的膠囊：先出現依種類分的膠囊，再點才看到命令", async () => {
            await clickNode("dsc__L0");
            await settled("法律 0 應展開", (s) => s.capsules.includes("grp__L0__辦法"));
            let s = await graphState();
            if (!s.labels.dsc__L0.includes("收合")) throw new Error(`展開後膠囊應改成「收合」：${s.labels.dsc__L0}`);
            if (s.commands !== 1) throw new Error(`只有單件的「施行細則」該直接可見：${JSON.stringify(s)}`);
            await clickNode("grp__L0__辦法");
            await settled("辦法分組應展開", (x) => x.commands === 3);
            await clickNode("dsc__L0");
            await settled("再點一次應收回法律 0", (x) => x.commands === 0 && x.labels.dsc__L0?.includes("點擊展開"));
            s = await graphState();
            if (s.laws !== 14) throw new Error(`收回後仍應有 14 部法律：${JSON.stringify(s)}`);
        });

        await step("搜尋被收起的法規：路徑上的膠囊與分組自己展開，節點被選取", async () => {
            await page.fill("[data-graph-search]", "合成命令 5b");
            await settled("應展開到「合成命令 5b」並選取它", (s) => s.selected.includes("C5b"));
        });

        await step("「怎麼讀這張圖」：關掉後重新整理仍收著，工具列的「怎麼讀」叫得回來", async () => {
            await page.click("[data-graph-guide-close]");
            await until("說明應收起", async () => !(await page.locator("[data-graph-guide]").isVisible()));
            if ((await page.locator("[data-graph-guide-toggle]").getAttribute("aria-expanded")) !== "false") throw new Error("說明收起後「怎麼讀」應是收合狀態");
            const focused = await page.evaluate(() => document.activeElement?.hasAttribute("data-graph-guide-toggle"));
            if (!focused) throw new Error("關掉說明後焦點應落在「怎麼讀」，不能掉到 body");
            await page.reload();
            await settled("重新整理後圖譜應建好", (s) => s.laws > 0);
            if (await page.locator("[data-graph-guide]").isVisible()) throw new Error("關掉過的說明重新整理後不該又出現");
            await page.click("[data-graph-guide-toggle]");
            await until("「怎麼讀」應叫回說明", async () => await page.locator("[data-graph-guide]").isVisible());
        });

        await step("起手問題：違憲失效的命令原本收在膠囊後面，按下去先把它們露出來再打亮；再按一次取消", async () => {
            await page.setViewportSize({ width: 1700, height: 900 });
            if (!(await page.locator("[data-graph-starters]").isVisible())) throw new Error("圖分層時說明裡應有「從這裡開始」");
            for (const kind of ["search", "invalid", "expand-all"]) {
                if (!(await page.locator(`[data-graph-starter='${kind}']`).isVisible())) throw new Error(`起手問題應有 ${kind}`);
            }
            const before = await graphState();
            if (before.shown.includes("C7a")) throw new Error("違憲失效的 C7a 一開始應該還收著");
            await page.click("[data-graph-starter='invalid']");
            await settled("違憲失效的命令應露出並打亮", (s) => s.shown.includes("C7a") && s.dimmed > 0);
            const on = await graphState();
            if (!on.capsules.includes("dsc__L7") || !on.labels.dsc__L7.includes("收合")) throw new Error(`通往它的膠囊應已展開：${JSON.stringify(on.labels.dsc__L7)}`);
            if ((await page.locator("[data-graph-starter='invalid']").getAttribute("aria-pressed")) !== "true") throw new Error("按下後應是按下狀態");
            if ((await page.locator(".ep-swimlane-pill[data-graph-filter-tier='invalid']").getAttribute("aria-pressed")) !== "true") throw new Error("圖例上的「違憲失效」也該同步打亮");
            await page.click("[data-graph-starter='invalid']");
            await settled("再按一次應取消打亮", (s) => s.dimmed === 0);
        });

        await step("起手問題：全部展開與收回法律層", async () => {
            await page.click("[data-graph-starter='expand-all']");
            await settled("全部展開", (s) => s.capsules.filter((id) => id.startsWith("dsc__")).every((id) => s.labels[id].includes("收合")) && s.commands >= 13);
            if ((await page.locator("[data-graph-starter='expand-all']").textContent()).trim() !== "收回法律層") throw new Error("展開後這顆應改叫「收回法律層」");
            await page.click("[data-graph-starter='expand-all']");
            await settled("收回法律層", (s) => s.commands === 0 && s.laws === 14);
            if ((await page.locator("[data-graph-starter='expand-all']").textContent()).trim() !== "全部展開") throw new Error("收回後這顆應改回「全部展開」");
        });

        await step("起手問題：找一部法規——邊打只選取，按 Enter 才展開它授權的命令", async () => {
            await page.click("[data-graph-starter='search']");
            const focused = await page.evaluate(() => document.activeElement?.hasAttribute("data-graph-search"));
            if (!focused) throw new Error("「找一部法規」應把焦點帶進搜尋框");
            await page.keyboard.type("合成法律 9");
            await settled("只打字應選取法律 9", (s) => s.selected.includes("L9"));
            if (!(await graphState()).labels.dsc__L9.includes("點擊展開")) throw new Error("只打字不該展開它授權的命令");
            await page.keyboard.press("Enter");
            await settled("按 Enter 應展開法律 9 授權的命令", (s) => s.labels.dsc__L9?.includes("收合"));
        });

        await step("檢視選項：點開看得到排版與全螢幕；Esc 收起並把焦點還給標題；選了排版就收起", async () => {
            await page.click(".ep-graph-options > summary");
            await until("面板應打開", async () => await page.locator(".ep-graph-options-panel").isVisible());
            for (const action of ["layout-stufenbau", "layout-indented", "layout-concentric", "toggle-edge-labels", "fullscreen"]) {
                if (!(await page.locator(`.ep-graph-options-panel [data-graph-action='${action}']`).isVisible())) throw new Error(`「檢視選項」裡應有 ${action}`);
            }
            if (shots) await page.locator(".ep-graph-stage").screenshot({ path: `${shots}/law-disclosure-options.png` });
            await page.keyboard.press("Escape");
            await until("Esc 應收起面板", async () => !(await page.locator(".ep-graph-options-panel").isVisible()));
            const focus = await page.evaluate(() => document.activeElement?.tagName);
            if (focus !== "SUMMARY") throw new Error(`收起後焦點應回到「檢視選項」：${focus}`);

            await page.click(".ep-graph-options > summary");
            await page.click(".ep-graph-options-panel [data-graph-action='layout-indented']");
            await until("選了排版應收起面板", async () => !(await page.locator(".ep-graph-options-panel").isVisible()));
            await until("法律樹結構應生效", async () => (await page.locator("[data-graph-action='layout-indented']").getAttribute("aria-pressed")) === "true");
        });
    },

    // 法規體系與合規的版面與導覽：查詢條件收成一列摘要，圖譜在 1280×800 就看得到；分頁列黏在頂端；
    // 「法規目錄」（瀏覽母法體系的抽屜）與圖譜的「法律樹結構」排版不再同名。
    async "law-workbench-layout"() {
        const pageTop = (sel) => page.evaluate((s) => { const el = document.querySelector(s); return el ? Math.round(el.getBoundingClientRect().top + scrollY) : null; }, sel);

        await step("登入後前往法規體系與合規：條件收成一列摘要，圖譜在 1280×800 看得到", async () => {
            await signIn();
            await page.setViewportSize({ width: 1280, height: 800 });
            await page.goto(`${base}/portal/${tenant}/laws`);
            await until("圖譜應建好", async () => (await page.evaluate(() => Boolean(document.querySelector(".ep-graph-canvas")?._g6Instance))) === true);
            await page.waitForTimeout(800);
            const summary = await page.evaluate(() => ({
                open: document.querySelector(".ep-conditions").open,
                text: document.querySelector(".ep-conditions-summary").textContent.replace(/\s+/g, " ").trim(),
            }));
            if (summary.open) throw new Error("有結果時查詢條件應收成一列");
            if (!summary.text.includes("環境保護") || !summary.text.includes("現行")) throw new Error(`摘要應列出領域與基準日：${summary.text}`);
            const canvasTop = await pageTop(".ep-graph-canvas");
            // 以前條件占一整張卡、卡片標題下還有一段說明，畫布從 633px 才開始，800px 高的視窗只露出 167px；現在要露出一半以上。
            if (800 - canvasTop < 280) throw new Error(`圖譜畫布離頂端 ${canvasTop}px，1280×800 只露出 ${800 - canvasTop}px`);
            if (shots) await page.screenshot({ path: `${shots}/law-layout-1280.png` });
        });

        await step("目錄與排版不同名：抽屜叫「法規目錄」，圖譜排版叫「法律樹結構」", async () => {
            const names = await page.evaluate(() => ({
                catalog: document.querySelector("[data-workbench-toggle='catalog']").textContent.replace(/\s+/g, " ").trim(),
                layout: document.querySelector("[data-graph-action='layout-indented']").textContent.trim(),
                catalogLabel: document.querySelector("#ep-workbench-catalog").getAttribute("aria-label"),
            }));
            if (!names.catalog.startsWith("法規目錄") || names.catalogLabel !== "法規目錄") throw new Error(`目錄抽屜應叫法規目錄：${JSON.stringify(names)}`);
            if (names.layout !== "法律樹結構" || names.catalog.includes("法律樹結構")) throw new Error(`兩者不該同名：${JSON.stringify(names)}`);
        });

        await step("調整：展開後三個欄位與套用鈕都在，再按一次收回", async () => {
            await page.click(".ep-conditions-summary");
            await until("條件應展開", async () => (await page.evaluate(() => document.querySelector(".ep-conditions").open)) === true);
            const sizes = await page.evaluate(() => ["#f-law-cat", "#f-law-q", "#f-law-as-of", ".ep-workbench-bar button[type='submit']"].map((s) => Math.round(document.querySelector(s).getBoundingClientRect().height)));
            if (sizes.some((h) => h < 40)) throw new Error(`展開後欄位應有高度：${JSON.stringify(sizes)}`);
            await page.click(".ep-conditions-summary");
            await until("條件應收回", async () => (await page.evaluate(() => document.querySelector(".ep-conditions").open)) === false);
        });

        await step("分頁列黏在頂欄底下：捲下去仍看得到、沒有被頂欄蓋住", async () => {
            const r = await page.evaluate(async () => {
                const tabs = document.querySelector(".ep-workbench-main > .ep-tabs");
                const header = document.querySelector(".ep-portal-stage > .ep-shell-top");
                const scroller = document.scrollingElement;
                scroller.scrollTop = 400;
                await new Promise((resolve) => setTimeout(resolve, 150));
                const rect = tabs.getBoundingClientRect();
                const hit = document.elementFromPoint(rect.left + 40, rect.top + rect.height / 2);
                return {
                    scrolled: Math.round(scroller.scrollTop),
                    delta: Math.round(rect.top - header.getBoundingClientRect().bottom),
                    visible: Boolean(hit && tabs.contains(hit)),
                };
            });
            if (r.scrolled < 100) throw new Error(`頁面應該要能捲動：${JSON.stringify(r)}`);
            if (r.delta < -1 || r.delta > 2) throw new Error(`分頁列應黏在頂欄底下：${JSON.stringify(r)}`);
            if (!r.visible) throw new Error(`分頁列被別的東西蓋住了：${JSON.stringify(r)}`);
            if (shots) await page.screenshot({ path: `${shots}/law-layout-scrolled.png` });
        });
    },

    // 法規體系與合規工作列：下拉選單帶統一右側安全距與箭頭、按鈕與欄位依容器斷點對齊且可 RWD 換列。
    async "laws-toolbar"() {
        await step("登入後前往法規體系與合規", async () => {
            await signIn();
            await page.goto(`${base}/portal/${tenant}/laws`);
            await until("工作列應載入", async () => (await page.locator(".ep-workbench-bar").count()) === 1);
            // 查詢條件預設收成一列摘要；量版面要先展開，不然欄位沒有尺寸。
            await page.evaluate(() => { document.querySelector(".ep-conditions").open = true; });
        });

        const measure = () => page.evaluate(() => {
            const box = (el) => {
                const r = el.getBoundingClientRect();
                return { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height), right: Math.round(r.right), bottom: Math.round(r.bottom) };
            };
            const bar = document.querySelector(".ep-workbench-bar");
            const shell = document.querySelector(".ep-workbench-shell");
            const cat = document.querySelector("#f-law-cat");
            const q = document.querySelector("#f-law-q");
            const asOf = document.querySelector("#f-law-as-of");
            const submit = bar.querySelector("button[type='submit']");
            const catalog = document.querySelector("[data-workbench-toggle='catalog']"); // 在摘要列旁，不在條件表單裡
            const chevron = bar.querySelector(".ep-select-chevron");
            const hints = [...bar.querySelectorAll(".ep-hint")];
            const catStyle = getComputedStyle(cat);
            return {
                shellW: Math.round(shell.getBoundingClientRect().width),
                barOverflow: bar.scrollWidth > bar.clientWidth + 1,
                docOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
                cat: box(cat),
                q: box(q),
                asOf: box(asOf),
                submit: box(submit),
                catalog: box(catalog),
                chevron: chevron ? box(chevron) : null,
                catPadRight: parseFloat(catStyle.paddingRight),
                catAppearance: catStyle.appearance,
                hintOverflow: hints.some((h) => getComputedStyle(h).textOverflow === "ellipsis"),
                maxHintBottom: Math.max(...hints.map((h) => Math.round(h.getBoundingClientRect().bottom))),
            };
        });

        await step("桌機（1280px）：三欄輸入與套用鈕同列等高對齊，提示不截斷；法規目錄鈕在條件上方的摘要列", async () => {
            await page.setViewportSize({ width: 1280, height: 800 });
            await page.waitForTimeout(150);
            const m = await measure();
            if (m.barOverflow || m.docOverflow) throw new Error(`桌機出現水平溢位：${JSON.stringify(m)}`);
            if (m.catPadRight < 40 || !m.chevron || m.catAppearance !== "none") {
                throw new Error(`下拉選單樣式未套用：${JSON.stringify(m)}`);
            }
            if (m.hintOverflow) throw new Error("提示文字仍被 ellipsis 截斷");
            const controls = [m.cat, m.q, m.asOf, m.submit];
            const ys = controls.map((c) => c.y);
            const hs = controls.map((c) => c.h);
            if (Math.max(...ys) - Math.min(...ys) > 2) throw new Error(`桌機同列 Y 未對齊：${JSON.stringify(ys)}`);
            if (Math.max(...hs) - Math.min(...hs) > 2 || Math.min(...hs) < 44) {
                throw new Error(`桌機控制項高度不一或小於觸控目標：${JSON.stringify(hs)}`);
            }
            if (m.catalog.h < 44 || m.catalog.bottom > m.cat.y) throw new Error(`法規目錄鈕應在條件欄位上方的摘要列：${JSON.stringify({ catalog: m.catalog, cat: m.cat })}`);
            if (shots) await page.locator(".ep-workbench-bar").screenshot({ path: `${shots}/laws-desktop.png` });
        });

        await step("平板／精簡筆電（1024px）：三欄欄位並排，套用鈕置底右對齊", async () => {
            await page.setViewportSize({ width: 1024, height: 900 });
            await page.waitForTimeout(150);
            const m = await measure();
            if (m.barOverflow || m.docOverflow) throw new Error(`平板出現水平溢位：${JSON.stringify(m)}`);
            const fieldYs = [m.cat.y, m.q.y, m.asOf.y];
            if (Math.max(...fieldYs) - Math.min(...fieldYs) > 2) throw new Error(`平板三欄 Y 未對齊：${JSON.stringify(fieldYs)}`);
            if (m.submit.y <= m.maxHintBottom) throw new Error(`平板按鈕列應在欄位說明下方：${JSON.stringify({ submit: m.submit, maxHintBottom: m.maxHintBottom })}`);
            if (Math.abs(m.submit.right - m.asOf.right) > 3) throw new Error(`平板套用鈕右緣未對齊最右欄：${JSON.stringify({ submit: m.submit, asOf: m.asOf })}`);
            if (shots) await page.locator(".ep-workbench-bar").screenshot({ path: `${shots}/laws-tablet.png` });
        });

        await step("手機（390px）：單欄垂直堆疊且套用鈕與欄位等寬滿版", async () => {
            await page.setViewportSize({ width: 390, height: 844 });
            await page.waitForTimeout(150);
            const m = await measure();
            if (m.barOverflow || m.docOverflow) throw new Error(`手機出現水平溢位：${JSON.stringify(m)}`);
            if (!(m.cat.y < m.q.y && m.q.y < m.asOf.y && m.asOf.y < m.submit.y)) {
                throw new Error(`手機應單欄依序堆疊：${JSON.stringify(m)}`);
            }
            if (Math.abs(m.submit.w - m.cat.w) > 2) {
                throw new Error(`手機套用鈕應與欄位等寬：${JSON.stringify({ submit: m.submit, cat: m.cat })}`);
            }
            if (shots) await page.locator(".ep-workbench-bar").screenshot({ path: `${shots}/laws-mobile.png` });
        });
    },
};

let exitCode = 0;
try {
    if (!scenarios[scenario]) throw new Error(`沒有這個情境：${scenario}（有 ${Object.keys(scenarios).join("、")}）`);
    await scenarios[scenario]();
    const unexpected = problems.filter((p) => !knownNoise.some((noise) => noise.test(p)));
    if (unexpected.length > 0) throw new Error(`瀏覽器出現錯誤：\n${unexpected.join("\n")}`);
} catch (error) {
    exitCode = 1;
    console.log(`FAIL ${current} :: ${error.message}`);
    // 失敗常常是頁面上先丟了例外；只在成功收尾時才檢查的話，這條線索會不見。
    if (problems.length > 0) console.log(`瀏覽器在失敗前出現：${problems.join(" | ").slice(0, 600)}`);
    if (shots) {
        await page.screenshot({ path: `${shots}/${scenario}-failed.png` }).catch(() => {});
    }
}

await browser.close();
process.exit(exitCode);
