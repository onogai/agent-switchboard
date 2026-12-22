// Shared width and alignment for Manager pages with dense data tables.
export const managerPageSx = { width: '100%', maxWidth: 1440, mx: 'auto', minWidth: 0 } as const

// Compact navigation shared by the Manager's secondary tabs.
export const managerTabsSx = { minHeight: 36, minWidth: 0, '& .MuiTab-root': { minHeight: 36, minWidth: 0, px: 1.5, py: 0.75, textTransform: 'none' } } as const
