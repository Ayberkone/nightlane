# LinkedIn draft (English + Turkish)

<!-- facts: docs/launch/facts.md -->
Draft for the owner, nothing posted. Every number is from [`facts.md`](facts.md) (dated there); re-run `night_stats.py` and update facts.md first if you have newer data. The opening story is the toy run in facts.md: anyone can rebuild it in a minute, and the post says it was a test repo.

**How to post:** attach `docs/assets/demo.gif` to the post as its media (or `docs/assets/dashboard.png` if the gif is too big for the upload). Paste the post text as is: it is plain text (no Markdown, no link), so LinkedIn shows it as written. Put the repo link in the **first comment**, not in the post body (LinkedIn shows posts with outside links to fewer people); the first comment is the post's only link. Post in the evening, after the checklist at the top of [`launch-check.md`](launch-check.md), and stay around for an hour to answer comments.

**First comment (both languages):**

> GitHub: https://github.com/Ayberkone/nightlane
> Try it without an API key (the demo takes about 10 s): pipx install nightlane && nightlane demo

---

## English

The agent ticked 2 of 2 tasks and said "done".
Git could prove 1, and that 1 was an empty commit.

That was a small test repo, but it is the problem in one line. So I built nightlane, an open-source tool that checks what any agent did.

• nightlane verify reads the task list and git: each ticked task is VERIFIED (a real commit) or only CLAIMED. Empty commits and a commit reused for two tasks get flagged.
• The GitHub Action runs the same check on every PR, with no install step.
• nightlane demo plays a whole night on a toy repo in about 10 s. No agent, no account.

It can also run Claude Code for you overnight, one small task per cycle. A tick whose tests fail is rejected and goes back to the agent.

My own use so far: 80 lanes, 458 cycles, 105.9 hours unattended. The failures I counted weren't the AI: 38 times the resume prompt never reached the terminal (23 recovered on their own), and the laptop slept 26 times. I never hit a usage limit.

With autonomous agents, the hard part isn't intelligence. It's accountability.

Try nightlane verify on your agent's last run and tell me what it caught, or what it got wrong.

Python 3.9+, no dependencies, MIT licensed. Link in the first comment.

#AI #ClaudeCode #DeveloperTools #OpenSource #AIAgents

---

## Türkçe

Ajan 2 görevin 2'sini de işaretledi ve "bitti" dedi.
Git 1'ini kanıtlayabildi, o 1 de boş bir commit'ti.

Bu küçük bir test reposuydu ama sorunu tek satırda anlatıyor. Ben de nightlane'i yazdım: herhangi bir ajanın ne yaptığını kontrol eden açık kaynak bir araç.

• nightlane verify görev listesini ve git'i okuyor: işaretlenen her görev ya VERIFIED (gerçek bir commit) ya da sadece CLAIMED. Boş commit'ler ve iki göreve verilen aynı commit işaretleniyor.
• GitHub Action aynı kontrolü her PR'da yapıyor, kurulum adımı yok.
• nightlane demo bir oyuncak repoda koca bir geceyi yaklaşık 10 s'de oynatıyor. Ajan yok, hesap yok.

Claude Code'u gece sizin yerinize de çalıştırabiliyor, her döngüde tek küçük görev. Testi geçmeyen bir işaret reddediliyor ve ajana geri gidiyor.

Kendi kullanımım: 80 hat, 458 döngü, 105.9 saat gözetimsiz çalışma. Saydığım arızalar yapay zekadan değildi: 38 kez devam komutu terminale hiç ulaşmadı (23'ü kendi kendine toparlandı), laptop 26 kez uykuya geçti. Hiç kullanım limitine takılmadım.

Otonom ajanlarda zor olan zeka değil, hesap verebilirlik.

nightlane verify'ı ajanınızın son işinde deneyin; neyi yakaladı, nerede yanıldı, yazın.

Python 3.9+, bağımlılık yok, MIT lisanslı. Link ilk yorumda.

#YapayZeka #ClaudeCode #YazılımGeliştirme #AçıkKaynak #AIAgents
