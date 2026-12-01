<script lang="ts">
  import { iconPaths, type IconName } from "../lib/icons";

  let { name, flip = false }: { name: IconName; flip?: boolean } = $props();
</script>

<svg class="icon" class:flip aria-hidden="true" viewBox="0 0 24 24"><path d={iconPaths[name]} /></svg>

<style>
  .icon {
    width: 18px;
    height: 18px;
    flex: none;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.6;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .flip {
    transform: scaleX(-1);
  }
</style>
