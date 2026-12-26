# Güvenlik

## Açık bildirme

Bir güvenlik açığı bulduysanız deponun **Security** sekmesinden bildirin. Orada bildirim düğmesi görünmüyorsa
ayrıntı yazmadan kısa bir issue açın; özel bir iletişim yolu belirleyelim. Lütfen açık kapanmadan ayrıntıları yayımlamayın.

## Uygulama nasıl korunuyor

- Sunucu yalnızca kendi bilgisayarınızda (127.0.0.1) dinler. Başka adresten ya da başka bir siteden gelen istekler reddedilir.
- Projeler yalnızca tam kimlikleriyle açılır; kurgudaki dosya yolları proje klasörünün dışına çıkamaz.
- Yalnızca video dosyaları yüklenebilir; video uzantılı çalma listeleri reddedilir.
- Sayfalarda içerik güvenlik politikası (CSP) vardır; animasyonlar ağa kapalı bir pencerede çizilir.
- Anahtarlar `.env` dosyasında durur ve depoya girmez.

## Bilinmesi gerekenler

- Sunucuda parola yoktur. `--host 0.0.0.0` ile ağa açmayın; açacaksanız yalnızca güvendiğiniz ağda yapın ve
  bilgisayarın adını `KURGU_ALLOWED_HOSTS` ortam değişkenine yazın.
- Tanımadığınız kişilerden gelen video dosyalarını açarken ffmpeg'in güncel olduğundan emin olun.
