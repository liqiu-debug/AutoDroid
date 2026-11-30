<script setup>
defineProps({
  title: { type: String, required: true },
})
</script>

<template>
  <header class="ad-page-header">
    <div class="ad-page-title-row">
      <h1>{{ title }}</h1>
      <slot name="meta" />
    </div>
    <div v-if="$slots.actions" class="ad-page-actions">
      <slot name="actions" />
    </div>
  </header>
</template>
