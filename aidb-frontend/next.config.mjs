/** @type {import('next').NextConfig} */
const isDockerBuild = process.env.DOCKER_BUILD === 'true';

const nextConfig = {
  // Tauri masaüstü için statik export; Docker web sunucusu için standart Next.js server modu
  ...(isDockerBuild ? {} : { output: 'export' }),

  // Tauri'de göreceli asset yolları; Docker web'de kök yol ('') ki /login/ altında CSS 404 vermesin
  assetPrefix: isDockerBuild ? '' : (process.env.NODE_ENV === 'production' ? './' : ''),

  trailingSlash: !isDockerBuild,

  images: {
    unoptimized: true,
  },

  typescript: {
    ignoreBuildErrors: true,
  },
};

export default nextConfig;
