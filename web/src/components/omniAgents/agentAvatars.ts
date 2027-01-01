// Every avatar an agent can wear, by the name the server stores as its icon. The Factory
// Lead keeps its own avatar, so it is not listed here.
import type { PixelAvatarDefinition } from "@/components/pixelAvatars";
import { amie } from "@/components/pixelAvatars/avatars/amie";
import { axel } from "@/components/pixelAvatars/avatars/axel";
import { bean } from "@/components/pixelAvatars/avatars/bean";
import { bibi } from "@/components/pixelAvatars/avatars/bibi";
import { blob } from "@/components/pixelAvatars/avatars/blob";
import { boo } from "@/components/pixelAvatars/avatars/boo";
import { brio } from "@/components/pixelAvatars/avatars/brio";
import { bubbles } from "@/components/pixelAvatars/avatars/bubbles";
import { clover } from "@/components/pixelAvatars/avatars/clover";
import { cora } from "@/components/pixelAvatars/avatars/cora";
import { dewey } from "@/components/pixelAvatars/avatars/dewey";
import { ducky } from "@/components/pixelAvatars/avatars/ducky";
import { echo } from "@/components/pixelAvatars/avatars/echo";
import { faye } from "@/components/pixelAvatars/avatars/faye";
import { felix } from "@/components/pixelAvatars/avatars/felix";
import { fizz } from "@/components/pixelAvatars/avatars/fizz";
import { gemma } from "@/components/pixelAvatars/avatars/gemma";
import { gooey } from "@/components/pixelAvatars/avatars/gooey";
import { hattie } from "@/components/pixelAvatars/avatars/hattie";
import { hugo } from "@/components/pixelAvatars/avatars/hugo";
import { inky } from "@/components/pixelAvatars/avatars/inky";
import { juno } from "@/components/pixelAvatars/avatars/juno";
import { koda } from "@/components/pixelAvatars/avatars/koda";
import { margo } from "@/components/pixelAvatars/avatars/margo";
import { milo } from "@/components/pixelAvatars/avatars/milo";
import { misty } from "@/components/pixelAvatars/avatars/misty";
import { mochi } from "@/components/pixelAvatars/avatars/mochi";
import { nibbles } from "@/components/pixelAvatars/avatars/nibbles";
import { nimbus } from "@/components/pixelAvatars/avatars/nimbus";
import { ollie } from "@/components/pixelAvatars/avatars/ollie";
import { orbit } from "@/components/pixelAvatars/avatars/orbit";
import { peep } from "@/components/pixelAvatars/avatars/peep";
import { penny } from "@/components/pixelAvatars/avatars/penny";
import { pip } from "@/components/pixelAvatars/avatars/pip";
import { pogo } from "@/components/pixelAvatars/avatars/pogo";
import { pomme } from "@/components/pixelAvatars/avatars/pomme";
import { puff } from "@/components/pixelAvatars/avatars/puff";
import { quill } from "@/components/pixelAvatars/avatars/quill";
import { rivet } from "@/components/pixelAvatars/avatars/rivet";
import { roary } from "@/components/pixelAvatars/avatars/roary";
import { rory } from "@/components/pixelAvatars/avatars/rory";
import { ruby } from "@/components/pixelAvatars/avatars/ruby";
import { sol } from "@/components/pixelAvatars/avatars/sol";
import { squircle } from "@/components/pixelAvatars/avatars/squircle";
import { stella } from "@/components/pixelAvatars/avatars/stella";
import { sundae } from "@/components/pixelAvatars/avatars/sundae";
import { tango } from "@/components/pixelAvatars/avatars/tango";
import { tilda } from "@/components/pixelAvatars/avatars/tilda";
import { vixie } from "@/components/pixelAvatars/avatars/vixie";
import { wisp } from "@/components/pixelAvatars/avatars/wisp";
import { ziggy } from "@/components/pixelAvatars/avatars/ziggy";

/** Avatars by the icon name the server stores for an agent (`omnigent/server/omni_agents.py`). */
export const AGENT_AVATARS: Readonly<Record<string, PixelAvatarDefinition>> = {
  pip,
  blob,
  squircle,
  mochi,
  gemma,
  dewey,
  bean,
  nimbus,
  clover,
  hugo,
  orbit,
  tilda,
  brio,
  felix,
  koda,
  milo,
  margo,
  penny,
  ziggy,
  sol,
  bibi,
  echo,
  faye,
  puff,
  quill,
  sundae,
  juno,
  fizz,
  amie,
  pogo,
  peep,
  inky,
  nibbles,
  hattie,
  cora,
  bubbles,
  rivet,
  ducky,
  rory,
  tango,
  pomme,
  boo,
  misty,
  stella,
  wisp,
  roary,
  gooey,
  ollie,
  axel,
  vixie,
  ruby,
};
