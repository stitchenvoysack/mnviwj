// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
/** Line Item 品牌标志：直接使用说明册提供的转曲 SVG，黑白随系统主题切换，不改色、不加效果。 */
type Variant = 'symbol' | 'lockup' | 'wordmark';

const ALT: Record<Variant, string> = {
  symbol: 'Line Item',
  lockup: 'Line Item',
  wordmark: 'Line Item',
};

export function Brand({ variant, className, decorative }: { variant: Variant; className?: string; decorative?: boolean }) {
  const base = `/brand/line-item-${variant}`;
  return (
    <picture className={`brand-mark brand-${variant}${className ? ` ${className}` : ''}`}>
      <source srcSet={`${base}-white.svg`} media="(prefers-color-scheme: dark)" />
      <img src={`${base}-black.svg`} alt={decorative ? '' : ALT[variant]} draggable={false} />
    </picture>
  );
}
