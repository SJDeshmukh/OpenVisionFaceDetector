import { useState } from 'react';
import { Outlet } from 'react-router-dom';
import { Sidebar, Topbar } from './EnterpriseLayout';
import XChat from './XChat';

const Layout = () => {
  const [isSidebarOpen, setIsSidebarOpen] = useState(false);

  return (
    <div className="app-shell min-h-screen w-full min-w-0 max-w-full overflow-x-clip font-inter">
      <Sidebar isOpen={isSidebarOpen} onClose={() => setIsSidebarOpen(false)} />
      <Topbar onToggleSidebar={() => setIsSidebarOpen(!isSidebarOpen)} />
      <main className="min-h-screen w-full min-w-0 max-w-full overflow-x-clip pt-16 transition-all duration-300 lg:pl-64">
        <div className="app-content mx-auto w-full max-w-[1640px] min-w-0 p-3 sm:p-5 lg:p-8 xl:p-10">
          <Outlet />
        </div>
      </main>
      <XChat />
    </div>
  );
};

export default Layout;
