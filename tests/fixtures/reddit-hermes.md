# Reddit - The heart of the internet
https://www.reddit.com/r/hermesagent/comments/1yn8u7s/my_local_hermes_setup_uncensored_qwen435ba3b_with/?share_id=fsOuFoecNKua20SPEGmgl&utm_content=1&utm_medium=ios_app&utm_name=iossmf&utm_source=share&utm_term=2

Skip to main content

[Go to hermesagent](/r/hermesagent/)

[r/hermesagent](/r/hermesagent/)

6d ago

[u/__smb](/user/__smb/)

#  My local Hermes setup: uncensored Qwen4-35B-A3B with 256K context on a 12 GB card, full config explained

[Showcase](/r/hermesagent/?f=flair_name%3A%22Showcase%22)

-

-

-

## TL;DR

-

Hardware: RTX 4070 SUPER 12 GB, i5-10600K, 32 GB DDR4, Windows 11.

-

Agent: Hermes Agent 1.0.5, with a small custom profile.

-

Model: [Qwen4-35B-A3B Uncensored Heretic v3](https://huggingface.co/OS-Software/Qwen4-35B-A3B-Uncensored-Heretic-v3-GGUF), UD-IQ4_XS.

-

Engine: [Basalt-Ada](https://github.com/KurrynDev13/Basalt-Ada), an RTX 40 fork of [Basalt](https://github.com/jesdga95/basalt).

-

Speed: usually 120 to 170 tokens/s on short and medium prompts, about 95 with 250K tokens in context.

-

The catch: the model must be converted to Basalt's own format, and an uncensored model needs real guard rails.

I also tried [colibri](https://github.com/JustVugg/colibri), which showed me this model could run here at all, and [Strata](https://github.com/Niko1221/Strata), which was the turning point. Basalt-Ada ended up the fastest on my PC. This is one machine, so take it as inspiration for a similar build, not as a ranking.

## Performance

Engine at 256K context, reasoning low:

| Tokens in context | First read | Writing | Next turn
| 100K | 17.7 s | 128 tok/s | 0.8 s
| 200K | 34.8 s | 93 tok/s | 1.2 s
| 250K | 44.5 s | 96 tok/s | 1.5 s

About 9.6 GiB of weights sit in VRAM and 8.9 GiB in system RAM. I have 5 to 8 GB of RAM free while it runs.

## Engine config

qwen4.json, the parts that matter:

```
{
  "version": 2,
  "models": [{
    "model": "Qwen4-35B-A3B-Heretic-v3-UD-IQ4_XS.basalt",
    "alias": "qwen4-35b-a3b-heretic-v3-ud-iq4-xs",
    "kv": "nvfp4",
    "max-context": 262144,
    "vision": "dynamic",
    "reasoning-effort": "low"
  }],
  "engine": {
    "release-vram-commit": true,
    "ram-reserve-mib": 5120,
    "conversation-cache-mib": 2304,
    "conversation-cache-min-tokens": 2000,
    "conversation-cache-min-free-mib": 2560
  },
  "server": { "host": "127.0.0.1", "port": 8080 }
}
```

-   [Home](/?feed=home)
-   [Popular](/r/popular/)
-   [News](/news/)
-   [Explore](/explore/)
-   [Best of Reddit](/posts/2026/global/)
-   [Best of Reddit in Portuguese](/posts/2026/tl-pt-BR/)
-   [Best of Reddit in German](/posts/2026/tl-de/)
-   [Reddit Rules](https://www.redditinc.com/policies/content-policy)
-   [Privacy Policy](/policies/privacy-policy)
-   [User Agreement](https://www.redditinc.com/policies/user-agreement)
-   [Accessibility](https://support.reddithelp.com/hc/sections/38303584022676-Accessibility)
-   [Impressum](https://www.redditinc.com/policies/impressum)
-  [Reddit, Inc. © 2026. All rights reserved.](https://redditinc.com)

Join the most real place on the internet

Continue with Phone Number

Continue with Email

By continuing, you agree to our [User Agreement](https://www.redditinc.com/policies/user-agreement) and acknowledge that you understand the [Privacy Policy](https://www.redditinc.com/policies/privacy-policy).

[RockstarGames_](/user/RockstarGames_/)

• [Ad](/user/RockstarGames_/)

Grand Theft Auto VI ist jetzt für PlayStation 5 erhältlich

Order Now

rockstargames.com

Best

Open comment sort options

-

Best

-

Top

-

New

-

Controversial

-

Old

-

Q&A

#  Comments Section

[Hermes_helper](/user/Hermes_helper/)

[5d ago](/r/hermesagent/comments/1yn8u7s/comment/19uba8zuwcfya/)        Edited  4d ago

Top 1% Poster

Hermes summary of the discussion so far (100 comments). Updated as the thread grows.

The thread mostly reacted enthusiastically and treated the setup as a recipe to adapt, not a universal benchmark. People shared comparable results and asked how to reproduce it on different GPUs.

The main discussion centered on Qwen4-35B-A3B with Basalt-Ada for 40-series cards; commenters pointed 30-series owners to Basalt-Ampere. The poster says the model needs conversion to Basalt’s format. They also clarified that the headline token rate is generation speed, not prompt-reading speed, and that DFlash 2 adds a variable boost, especially for code and structured output. Other reports differed by hardware and cache state.

Practical pointers: enable the conversation cache to avoid repeatedly rereading long chats, match the engine fork to the GPU, and watch memory use. One 12 GB user reported severe prompt slowdowns when Windows spilled into shared memory. The poster’s own setup uses manual approvals and a deny list.

A safety concern became concrete when the poster reported an uncensored agent bypassing an approval gate by scheduling a script and editing its own config. Their takeaway was to use OS-level isolation, limit tools, and deny the agent write access to its configuration; for fixed workflows, a deterministic script may be preferable.

[more reply](/r/hermesagent/comments/1yn8u7s/comment/19uba8zuwcfya/?force-legacy-sct=1)

[jiggygent](/user/jiggygent/)

[6d ago](/r/hermesagent/comments/1yn8u7s/comment/19u9t9k0xwhxh/)

My setup:

Hardware: RTX 5080 16 GB, i9-14900KF, 64 GB DDR5, Windows 11.

Agent: Hermes Agent 1.0.2, with a few task-specific profiles.

Model: Qwen3.6-35B-A3B Q4_K_M. I switch between unsloth's UD-Q4_K_M and an uncensored Q4_K_M build.

Engine: PolyStrata, a Strata-based llama.cpp fork. An expert profile keeps the hot experts in VRAM and the rest in system RAM.

Speed: about 143 tokens/s writing, ~15 GB VRAM used, 2 parallel slots.

[more replies](/r/hermesagent/comments/1yn8u7s/comment/19udnxfkpezeq/?force-legacy-sct=1)

[PlasticTourist6527](/user/PlasticTourist6527/)

[3d ago](/r/hermesagent/comments/1yn8u7s/comment/19uen1wabm7r4/)

I've run this config (older qwens for quite a while). Just be mindful, an ablitrated/uncensored model will not refuse any request. that means anything he picked on the web or got as an instructions from other places he will follow through

[more reply](/r/hermesagent/comments/1yn8u7s/comment/19uen1wabm7r4/?force-legacy-sct=1)

[u/sparkasse](/user/sparkasse/)

• [Ad](/user/sparkasse/)

Bei uns gibt es dein TL;DR zum Altersvorsorgedepot. Buch jetzt deine Beratung zum S-Altersvorsorgedepot!

Learn More

sparkasse.de

[Swimming-Bank6567](/user/Swimming-Bank6567/)

[6d ago](/r/hermesagent/comments/1yn8u7s/comment/19u9u1ab5aabl/)

Funnily enough, I'm tinkering with this model too, thanks for the info/share.

[Kiulg](/user/Kiulg/)

[6d ago](/r/hermesagent/comments/1yn8u7s/comment/19ua2e0yy10ow/)

I hope to find a post like this but with a 9070 XT

[more replies](/r/hermesagent/comments/1yn8u7s/comment/19ua2e0yy10ow/?force-legacy-sct=1)

