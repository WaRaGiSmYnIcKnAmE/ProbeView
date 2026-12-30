#ifndef PROBEVIEW_TRACE_H
#define PROBEVIEW_TRACE_H
/* Define PROBEVIEW_IMPLEMENTATION in exactly one C file before including.
 * Single writer only. Use a clock in milliseconds that includes sleep time.
 * Call PV_TRACE(my_variable, ms) immediately after the write of interest.
 * STM32 little endian Cortex-M, non-cached SRAM. */
#include <stdint.h>
#ifndef PV_CAPACITY
#define PV_CAPACITY 64u
#endif
#if PV_CAPACITY < 2 || PV_CAPACITY > 1024 || (PV_CAPACITY & (PV_CAPACITY-1))
#error PV_CAPACITY must be a power of two between 2 and 1024
#endif
typedef struct { uint32_t seq, ms, value; } PV_Slot;
typedef struct {
    uint32_t magic, capacity, address, width, head;
    PV_Slot slots[PV_CAPACITY];
} PV_Trace;
#ifdef PROBEVIEW_IMPLEMENTATION
volatile PV_Trace pv_trace = {0x31545650u, PV_CAPACITY, 0, 0, 0, {{0,0,0}}};
#else
extern volatile PV_Trace pv_trace;
#endif
/* The first variable binds this ring until reset. Ignore a different address. */
static inline void pv_emit(const volatile void *ptr, uint32_t width, uint32_t ms) {
    uint32_t addr=(uint32_t)(uintptr_t)ptr, value=0, i, head;
    volatile PV_Slot *slot;
    if (!width || width>4) return;
    if (!pv_trace.address) {pv_trace.width=width; pv_trace.address=addr;}
    if (pv_trace.address!=addr || pv_trace.width!=width) return;
    for(i=0;i<width;i++) value |= ((uint32_t)((const volatile uint8_t *)ptr)[i]) << (8*i);
    head=pv_trace.head;
    slot=&pv_trace.slots[head & (PV_CAPACITY-1)];
    slot->seq=head; /* invalidate old slot */
    slot->ms=ms;
    slot->value=value;
    slot->seq=head+1u;
    pv_trace.head=head+1u;
}
#define PV_TRACE(var,ms) pv_emit(&(var),sizeof(var),(uint32_t)(ms))
#endif
