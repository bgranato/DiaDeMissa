// Bruno, 29/12/2026: dentro da missa o resumo aparece inteiro, sem botão de
// expandir/recolher (isso fica só na home).
import src from './ReadingScreen.tsx?raw'

describe('ReadingScreen: resumo da missa', () => {
  it('não tem botão de expandir nem corte de 3 linhas dentro da missa', () => {
    expect(src).not.toMatch(/Ver mais|Ver menos|WebkitLineClamp|descricaoExpandida/)
  })
})
